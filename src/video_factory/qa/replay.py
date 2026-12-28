"""Private offline evidence for the selected edit. No writes to run or cache."""

import json
from html import escape
from pathlib import Path

import cv2
import numpy as np

from video_factory.continuity.bible import resolve
from video_factory.images import read_image, write_image
from video_factory.providers.replay import replay
from video_factory.storage import digest, read, write

from . import edited
from .continuity import boundary, delta, thumbnail
from .visual import corners


def direction(snapshot):
    source = Path(snapshot.get("source", ""))
    if not source.is_file() or digest(source) != snapshot.get("scenario_sha256"):
        return {}
    doc = read(source)
    assets = {
        k: str((source.parent / v).resolve()) for k, v in doc.get("assets", {}).items()
    }
    state = doc.get("bible", {}).get("initial", {}).copy()
    scenes = {}
    for scene in doc["scenes"]:
        if "actions" in scene and "bible" in doc:
            resolve(doc, scene, state, assets)
        scene["roles"] = [
            dict(r, path=assets[r["asset"]]) for r in scene.get("references", [])
        ]
        scenes[scene["id"]] = scene
    return scenes


def beats(scene, duration):
    t = 0
    for action in scene.get("actions", []):
        length = action["duration_seconds"]
        end = t + length if length != "remaining" else duration
        yield dict(action, seconds=[t, end])
        t = end


def leaves(state, prefix=""):
    for k, v in state.items():
        if isinstance(v, dict):
            yield from leaves(v, prefix + k + ".")
        else:
            yield prefix + k, v


def compare_state(before, after, changes):
    left, right, allowed = map(lambda s: dict(leaves(s)), (before, after, changes))
    return {
        key: dict(
            outgoing=left.get(key),
            incoming=right.get(key),
            result="unknown"
            if key not in left or key not in right
            else "match"
            if left[key] == right[key]
            else "intentional change"
            if allowed.get(key) == right[key]
            else "conflict",
        )
        for key in sorted(left.keys() | right.keys())
    }


class Stills:
    def __init__(self, root):
        self.root = root
        self.pixels = {}

    def save(self, image):
        if image is None:
            return None
        name = f"{len(self.pixels):05d}.jpg"
        self.pixels[name] = thumbnail(image)
        h, w = image.shape[:2]
        scale = min(1, 960 / max(h, w))
        preview = cv2.resize(
            image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA
        )
        if not write_image(str(self.root / name), preview):
            raise OSError(name)
        return name

    def sample(self, path, indices):
        cap = cv2.VideoCapture(str(path))
        try:
            result = {}
            for i in sorted(set(indices)):
                if not cap.set(cv2.CAP_PROP_POS_FRAMES, i):
                    raise ValueError(f"Cannot seek to frame {i}")
                ok, image = cap.read()
                if not ok:
                    raise ValueError(f"Missing frame {i}")
                result[i] = self.save(image)
            return result
        finally:
            cap.release()

    def difference(self, a, b):
        if a and b:
            return delta(self.pixels[a], self.pixels[b])
        return None


def inspect_shot(stills, row, prior, threshold):
    sent = row["provider"]
    opening = sent["opening"]
    for asset in [opening, *sent["references"], *sent.get("image_references", [])]:
        if asset.get("path"):
            asset["still"] = stills.save(read_image(asset["path"]))
            if not asset["still"]:
                asset["status"] = "unavailable"
    anchor = opening.get("still")
    for ref in sent["references"]:
        if ref["role"] != "environment":
            continue
        ref["environment_check"] = "unknown"
        if anchor and ref.get("still") and ref["status"] == "verified":
            # Refuse cutouts, portraits with a different aspect, and alpha mattes.
            a, b = (read_image(x["path"], cv2.IMREAD_UNCHANGED) for x in (opening, ref))
            if (
                all(
                    x.ndim == 3 and x.shape[2] == 3 and x.dtype == np.uint8
                    for x in (a, b)
                )
                and a.shape[0] * b.shape[1] == a.shape[1] * b.shape[0]
            ):
                ref["environment_check"] = dict(
                    corner_delta=delta(corners(a), corners(b)), confidence="low"
                )
    first = None
    if sent["raw"]:
        first = stills.sample(sent["raw"], [0])[0]
    row["provider_frame_zero"] = first
    issues = []
    fields = {}
    if prior:
        fields = compare_state(prior["end"], row["start"], row["changes"])
        for key, item in fields.items():
            if item["result"] == "conflict":
                issues.append(dict(stage="direction", field=key))
    if sent.get("receipt"):
        if not sent["audio"]["matches_plan"]:
            issues.append(dict(stage="input", field="audio"))
        if sent["prompt_sha256"] != sent["planned_prompt_sha256"]:
            issues.append(dict(stage="input", field="prompt"))
        if (
            sent.get("image_prompt")
            and sent["image_prompt"] != sent["planned_image_prompt"]
        ):
            issues.append(dict(stage="input", field="image prompt"))
        for group in ("references", "image_references"):
            for ref in sent.get(group, []):
                if ref["matches_plan"] is False or (
                    group == "references" and not ref["binding"]
                ):
                    issues.append(
                        dict(stage="input", field=group, number=ref["planned_number"])
                    )
        if (
            opening["status"] == "ambiguous"
            or (
                row.get("expected_image_sha256")
                and opening["sha256"] != row["expected_image_sha256"]
            )
            or (bool(opening["binding"]) != (sent["strategy"] != "reference_only"))
        ):
            issues.append(dict(stage="input", field="opening"))
    if anchor and first:
        finding = boundary(stills.pixels[anchor], stills.pixels[first], threshold)
        if finding:
            issues.append(
                dict(
                    stage="render",
                    field="opening pixels",
                    region_peak=finding["region_peak"],
                )
            )
    if anchor and prior and sent["strategy"] == "previous_frame":
        previous = prior["samples"][-1]["still"]
        if boundary(stills.pixels[previous], stills.pixels[anchor], threshold):
            issues.insert(
                next(
                    (i for i, x in enumerate(issues) if x["stage"] == "render"),
                    len(issues),
                ),
                dict(stage="input", field="previous frame pixels", confidence="low"),
            )
    row["checks"] = dict(
        outgoing_to_intent=fields or "unknown",
        intent_to_opening="conflict"
        if any(x["field"] == "opening" and x["stage"] == "input" for x in issues)
        else "not applicable"
        if opening["status"] == "not applicable"
        else "unknown",
        opening_to_zero=stills.difference(anchor, first),
        zero_to_edit=[
            dict(frame=f["frame"], delta=stills.difference(first, f["still"]))
            for f in row["samples"]
        ],
    )
    row.update(
        issues=issues,
        earliest_supported_stage=issues[0]["stage"] if issues else "unknown",
    )
    if prior:
        outgoing = prior["samples"][-1]["still"]
        incoming = row["samples"][0]["still"]
        return dict(
            before=prior["id"],
            after=row["id"],
            transition=row["transition"],
            outgoing=[
                dict(f, signed_seconds=(f["frame"] - prior["frames"][1]) / prior["fps"])
                for f in prior["samples"]
                if "tail" in f["uses"]
            ],
            opening=anchor,
            incoming=[
                dict(f, signed_seconds=(f["frame"] - row["frames"][0]) / row["fps"])
                for f in row["samples"]
                if "head" in f["uses"]
            ],
            outgoing_to_opening=stills.difference(outgoing, anchor),
            cut_delta=stills.difference(outgoing, incoming),
            fields=fields,
            regional_review=boundary(
                stills.pixels[outgoing], stills.pixels[incoming], threshold
            ),
        )


def shots(snapshot, unit, entry, scene, outputs, stills):
    qa = read(entry["qa"])
    fps, n = qa["fps"], qa["frames"]
    attempts = entry.get("attempts", [])
    selected = [a["attempt"] for a in attempts if a["qa"] == entry["qa"]]
    take = (
        selected[0]
        if len(selected) == 1
        else "ambiguous"
        if selected
        else "unavailable"
    )
    expected = unit.get("expected", {})
    clips = [unit.get("request"), *unit.get("continuations", [])]
    actions = list(beats(scene, unit["duration_seconds"]))
    offset = 0
    elapsed = 0
    base = unit.get("start_frame", 0) / snapshot.get("fps", fps)
    for i, clip in enumerate(clips):
        last = i == len(clips) - 1
        if clip:
            provider = replay(
                entry, i, clip, scene.get("roles", []), snapshot["files"], outputs
            )
        else:
            provider = dict(
                strategy="source",
                opening=dict(status="not applicable"),
                raw=None,
                references=[],
            )
        start = offset
        if not last:
            elapsed += clip["keep_frames"] / clip["settings"]["force_fps"]
        offset = n if last else round(elapsed * fps)
        if not start < offset <= n:
            raise ValueError("Clip timing disagrees with selected edit")
        local = [
            a
            for a in actions
            if a["seconds"][0] < offset / fps and a["seconds"][1] > start / fps
        ]
        heads = {start, start + round(fps / 2), start + round(fps) - 1}
        tails = {offset - 1, offset - round(fps / 2), offset - round(fps)}
        mid = {
            int(
                (max(a["seconds"][0] * fps, start) + min(a["seconds"][1] * fps, offset))
                / 2
            )
            for a in local
        }
        indices = sorted(j for j in heads | tails | mid if start <= j < offset)
        path = edited(entry)
        samples = [
            dict(
                frame=j,
                seconds=base + j / fps,
                still=name,
                uses=[
                    k
                    for k, s in [("head", heads), ("tail", tails), ("beat", mid)]
                    if j in s
                ],
            )
            for j, name in stills.sample(path, indices).items()
        ]
        yield dict(
            id=f"{unit['id']}/{i + 1}",
            scene=unit["id"],
            clip=i + 1,
            frames=[start, offset],
            seconds=[base + start / fps, base + offset / fps],
            fps=fps,
            size=qa["size"],
            samples=samples,
            edit=path,
            master=entry.get("master"),
            qa=entry["qa"],
            take=take,
            transition=unit.get("transition", "cut") if not i else "continuation",
            actions=local,
            initial_state=local[0].get("initial_state")
            if local and local[0]["seconds"][0] >= start / fps
            else None,
            final_state=local[-1].get("final_state")
            if local and local[-1]["seconds"][1] <= offset / fps
            else None,
            opening=scene.get("opening_composition") if not i else None,
            ending=scene.get("ending_composition") if last else None,
            camera=scene.get("camera"),
            lighting=scene.get("lighting"),
            environment=scene.get("environment"),
            start=expected.get("start", {}) if not i else {},
            end=expected.get("end", {}) if last else {},
            changes=expected.get("changes", {}) if not i else {},
            provider=provider,
            expected_image_sha256=snapshot["files"].get(
                clip["settings"].get("image_start")
            )
            if clip
            else None,
            direction_origin="verified scenario" if scene else "unavailable",
        )


def export(directory, folder, snapshot, status, report, outputs):
    root = Path(directory).resolve()
    if root.is_relative_to(folder.parent.resolve()):
        raise ValueError(
            "Choose an output directory outside the runs and scene cache tree"
        )
    root.mkdir(parents=True, exist_ok=True)
    if any(root.iterdir()):
        raise ValueError("Choose an empty output directory")
    scenes = direction(snapshot)
    stills = Stills(root)
    rows = []
    seams = []
    for unit, entry in zip(
        snapshot["units"], status.get("scenes", [status]), strict=True
    ):
        threshold = unit.get("visual", {}).get("thresholds", {}).get("boundary", 26)
        for row in shots(
            snapshot, unit, entry, scenes.get(unit["id"], {}), outputs, stills
        ):
            seam = inspect_shot(stills, row, rows[-1] if rows else None, threshold)
            if seam:
                seams.append(seam)
            rows.append(row)
    evidence = dict(
        audit=report,
        plan_sha256=digest(folder / "plan.json"),
        status_sha256=digest(folder / "status.json"),
        shots=rows,
        seams=seams,
        scenario=snapshot.get("source"),
        scenario_sha256=snapshot.get("scenario_sha256"),
        origins=dict(
            direction="Verified scenario actions, compositions, lighting, camera and environment with bible resolution",
            state="plan.json units.expected, changes apply only to their named fields",
            timing="Plan scene offset, retained clip lengths and selected edit QA, half-open intervals",
            take="status.json selected entry by QA path, master and edit from that entry",
            provider="Saved video and image receipts beside selected raw clips. Planned fields from plan.json. SHA-256 of UTF-8 prompts and asset bytes",
            samples="Selected edit frames. Provider zero is separately decoded from raw video",
            checks="Advisory mean absolute BGR differences at 64 x 36. Semantic image alignment requires human review",
        ),
        original=[
            dict(
                continuity=e.get("continuity"),
                attempts=e.get("attempts"),
                findings=e.get("findings"),
            )
            for e in status.get("scenes", [status])
        ],
    )
    write(root / "evidence.json", evidence)
    (root / "index.html").write_text(page(evidence), encoding="utf8")
    return dict(index=str(root / "index.html"), shots=len(rows), seams=len(seams))


def page(data):
    def details(label, value):
        return f"<details><summary>{label}</summary><pre>{escape(json.dumps(value, indent=2, ensure_ascii=False))}</pre></details>"

    def still(name, label):
        image = (
            f'<a href="{name}"><img loading="lazy" src="{name}"></a>'
            if name
            else "Unavailable"
        )
        return f"<figure>{image}<figcaption>{escape(label)}</figcaption></figure>"

    html = [
        """<!doctype html><meta charset="utf-8"><title>Continuity review</title>
    <style>body{background:#14191e;color:#eee;font:16px system-ui;margin:3vw}
    a,summary,h2{color:#87ded5}figure{display:inline-block;margin:5px;vertical-align:top;max-width:23vw}
    img{width:21vw;height:14vw;object-fit:contain;background:#080b10}
    pre,body{white-space:normal;overflow-wrap:anywhere}pre{white-space:pre-wrap}summary{cursor:pointer;padding:6px}
    section{border-top:1px solid #456;margin-top:2em}</style>
    <h1>Private continuity review</h1><a href="evidence.json">Evidence JSON</a>
    <p>Advisory only. Pixel differences include camera and editing changes. Check intent by eye. Null means unavailable or unspecified.</p>""",
        details("Evidence sources", data["origins"]),
        details("Original incidents and attempts", data["original"]),
        details(
            "Legacy visual audit including unfiltered reference warnings", data["audit"]
        ),
        "<nav>"
        + " &nbsp; ".join(
            f'<a href="#shot-{i}">{escape(row["id"])}</a>'
            for i, row in enumerate(data["shots"])
        )
        + "</nav>",
    ]
    for i, row in enumerate(data["shots"]):
        p = row["provider"]
        html.append(
            f"<section id='shot-{i}'><h2>{escape(row['id'])} · {row['seconds'][0]:.3f}–{row['seconds'][1]:.3f}s · {p['strategy']} · take {row['take']}</h2>"
        )
        if i:
            seam = data["seams"][i - 1]
            html.append(
                f"<h3>{escape(seam['before'])} → {escape(row['id'])} · {escape(row['transition'])}</h3>"
            )
            for side in ["outgoing", "incoming"]:
                if side == "incoming":
                    html.append(
                        still(
                            seam["opening"],
                            "Effective opening · " + p["opening"]["status"],
                        )
                    )
                html.extend(
                    still(x["still"], f"{side} {x['signed_seconds']:+.3f}s")
                    for x in seam[side]
                )
            html.append(details("Cut comparison", seam))
        html.append(
            f"<p>Earliest supported stage <b>{row['earliest_supported_stage']}</b> | Direction from {row['direction_origin']}</p>"
        )
        if row["issues"]:
            html.append(
                f"<pre>{escape(json.dumps(row['issues'], ensure_ascii=False, indent=2))}</pre>"
            )
        for key in [
            "opening",
            "initial_state",
            "camera",
            "lighting",
            "environment",
            "final_state",
            "ending",
        ]:
            if row[key]:
                html.append(
                    f"<p><b>{key.replace('_', ' ').title()}</b> {escape(str(row[key]))}</p>"
                )
        for action in row["actions"]:
            html.append(
                f"<p><b>{action['seconds'][0]:.3f} to {action['seconds'][1]:.3f}s in scene</b> {escape(action['action'])}</p>"
            )
            for key in ("camera", "lighting", "initial_state", "final_state"):
                if action.get(key):
                    html.append(
                        f"<p>{key.replace('_', ' ').title()} {escape(str(action[key]))}</p>"
                    )
        html.append(details("Submitted prompt", p.get("prompt")))
        html.append(
            still(p["opening"].get("still"), "Opening · " + p["opening"]["status"])
        )
        html.append(still(row["provider_frame_zero"], "Provider frame zero"))
        for x in row["samples"]:
            html.append(
                still(x["still"], f"Edit {x['seconds']:.3f}s · " + ", ".join(x["uses"]))
            )
        for group in ["references", "image_references"]:
            for r in p.get(group, []):
                html.append(
                    still(
                        r.get("still"),
                        f"{group} {r['number'] or '?'} · {r['role']} · {r['status']}",
                    )
                )
        html.extend(
            [
                details("Checks", row["checks"]),
                details("Request, roles and provenance", row),
                "</section>",
            ]
        )
    return "".join(html)
