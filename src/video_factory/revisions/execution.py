"""Content-addressed revision workspace, independent of parent run directories."""

import shutil
from copy import deepcopy
from pathlib import Path

import numpy as np

from video_factory import postprocessing
from video_factory.assembly.episode import assemble
from video_factory.generation import boundary_image, render_unit
from video_factory.images import read_image
from video_factory.postprocessing import Cache, media
from video_factory.postprocessing import fingerprint as fp
from video_factory.postprocessing.repair import review as review_visual
from video_factory.providers.local import verify_workers
from video_factory.providers.server import render_server
from video_factory.providers.wangp import WanGP
from video_factory.qa import continuity, qa
from video_factory.storage import digest, environment, read, write

from . import check
from .decisions import catalog, component, state, validate_choice
from .inventory import parent


def verify(doc, snap, rows):
    doc = dict(doc, takes=catalog(doc))
    roots = [environment()["runs"]]
    assets = set()
    for ref in doc["parents"]:
        assets.update(parent(ref["run"])[1]["files"])

    def take(key):
        record = doc["takes"][key]
        path = Path(record["path"]).resolve()
        if str(path) not in assets and not any(path.is_relative_to(r) for r in roots):
            raise ValueError("Unauthorized take")
        if not path.is_file() or digest(path) != record["sha256"]:
            raise ValueError(f"Missing or changed take {key} at {path}")
        return record

    for row in rows:
        for name, value in row["selected"].items():
            if isinstance(value, str):
                record = take(value)
                event = dict(take=value, sha256=record["sha256"])
            else:
                if "donor" in value:
                    take(value["donor"])
                event = value
            validate_choice(doc, snap, row, dict(event, component=name))


def prepare(doc, snap, rows):
    doc = dict(doc, takes=catalog(doc))
    result = deepcopy(snap)
    jobs = []
    for row, u in zip(rows, result["units"], strict=True):
        finish = u["finish"]
        master = native = None
        for name, value in row["selected"].items():
            asset = doc["takes"][value] if isinstance(value, str) else value
            path = asset.get("path") or asset["file"]
            if name == "picture":
                master = Path(path)
            elif name == "native":
                native = Path(path)
                if not finish.setdefault("mix", {}).get("native"):
                    finish["mix"]["native"] = 1
            elif name == "soundtrack":
                result["soundtrack"]["path"] = path
            elif name.startswith("dialogue:"):
                start, end = component(row, name)
                line = next(
                    x
                    for x in row["dialogue"]
                    if x.get("action_id") == name.split(":", 1)[1]
                )
                tracks = finish.setdefault("dialogue", [])
                tracks[:] = [
                    t for t in tracks if (t["start"], t["end"]) != (start, end)
                ]
                if any(t["start"] < end and t["end"] > start for t in tracks):
                    raise ValueError("Overlapping dialogue")
                tracks.append(
                    dict(
                        speaker=line["speaker"],
                        file=path,
                        start=start,
                        end=end,
                        fit="error",
                    )
                )
            elif name == "effects":
                track = asset.get("evidence", {}).get(
                    "track", dict(start=0, end=u["duration_seconds"])
                )
                finish["effects"] = [dict(track, file=path, provider="file")]
            elif name == "music":
                track = asset.get("evidence", {}).get("track", {})
                finish["music"] = dict(track, enabled=True, provider="file", file=path)
        if master and finish.get("lip_sync", {}).get("mode") == "native":
            finish.pop("lip_sync")
        validation = dict(finish, source=str(master)) if master else finish
        u["models"] = postprocessing.run(
            result["source"],
            document=validation,
            validate=True,
            pending=bool(u["request"] and not master),
        )
        if u.get("singing"):
            u["models"].append("infinitetalk")
        evidence = (
            doc["takes"][row["selected"]["picture"]]["evidence"] if master else {}
        )
        reuse = None
        if (
            evidence.get("matching_finish")
            and evidence.get("edit_sha256")
            and not row["explicit"]
        ):
            edit = Path(evidence["selected_edit"]).resolve()
            if (
                edit.is_relative_to(environment()["runs"])
                and edit.is_file()
                and digest(edit) == evidence["edit_sha256"]
            ):
                reuse = edit
        jobs.append((master, native, reuse))
    return result, jobs


def seam(previous, current, opening):
    def sample(path, tail):
        _, v, _ = media.probe(path)
        count = int(v["nb_frames"])
        size = int(min(count, max(1, round(media.info(path)[1]))))
        start = count - size if tail else 0
        return [
            continuity.thumbnail(frame)
            for _, frame in continuity.frames(path, start, start + size, 1)
        ]

    left, right = sample(previous, True), sample(current, False)

    def delta(a, b):
        return round(float(np.abs(a.astype(float) - b).mean()), 4)

    actual = continuity.thumbnail(read_image(opening)) if opening else None
    return dict(
        outgoing_frames=len(left),
        incoming_frames=len(right),
        join=delta(left[-1], right[0]),
        outgoing_to_opening=delta(left[-1], actual) if actual is not None else None,
        opening_to_first=delta(actual, right[0]) if actual is not None else None,
        outgoing_motion=[delta(x, left[-1]) for x in left],
        incoming_motion=[delta(right[0], x) for x in right],
    )


def apply(doc, snap, report, allow_provider):
    if allow_provider:
        with render_server():
            return execute(doc, snap, report, WanGP(environment()))
    return execute(doc, snap, report, None)


def media_folder(root, doc):
    # Approvals change the review record, never the media or its checkpoints.
    edits = [e for e in doc["decisions"] if e["op"] != "approve"]
    return root / fp(["visual-review-v2", doc["baseline"], edits])


def publish(root, doc, export, rows):
    key = fp(doc)
    status = (
        "APPROVED"
        if all(r["approval"] == "approved" for r in rows)
        and not any(e["continuity"]["blocked"] for e in export["scenes"])
        else "NEEDS_REVIEW"
    )
    result = dict(export, revision=key, timeline=rows, approval=status)
    write(root / key / "export.json", result)
    return result


def execute(doc, snap, report, provider):
    rows = deepcopy(report["timeline"])
    if report["unresolved"]:
        raise ValueError(report["unresolved"])
    verify(doc, snap, rows)
    resolved, jobs = prepare(doc, snap, rows)
    config = environment()
    root = config["runs"] / "revisions"
    folder = media_folder(root, doc)
    receipt = folder / "media.json"
    if receipt.exists():
        saved = read(receipt)
        if (
            saved.get("media_key") != folder.name
            or digest(saved["final"]) != saved["sha256"]
            or any(digest(e["final"]) != e["sha256"] for e in saved["scenes"])
            or any(
                e["master_sha256"] and digest(e["master"]) != e["master_sha256"]
                for e in saved["scenes"]
            )
        ):
            raise ValueError("Changed revision export")
        for row, prior in zip(rows, saved["timeline"], strict=True):
            if row["selected"] != prior["selected"] or row["scene"] != prior["scene"]:
                raise ValueError("Changed revision selection")
            row["work"] = prior["work"]
        return publish(root, doc, saved, rows)
    for u, (_, _, reuse) in zip(resolved["units"], jobs, strict=True):
        if u["models"] and not reuse:
            if provider is None:
                raise ValueError("Model-dependent finishing requires --allow-provider")
            verify_workers(config, u["models"])
        visual = u.get("visual", {})
        if provider is None and (
            visual.get("depth")
            or any("box" not in t for t in visual.get("tracks", []))
            or (
                not reuse
                and any(r["kind"] == "ripple" for r in visual.get("repairs", []))
            )
        ):
            raise ValueError("Visual model work requires --allow-provider")
    cache = Cache(folder / "stages")
    shared = Cache(root / "scene-cache" / "stages")
    outputs = []
    entries = []
    joins = []
    prior = None
    checkpoint = folder / "progress.json"
    completed = read(checkpoint) if checkpoint.exists() else []
    takes = catalog(doc)
    generated = []
    for row, u, (master, native, reuse) in zip(
        rows, resolved["units"], jobs, strict=True
    ):
        opening = None
        mismatch = False
        picture = row["selected"].get("picture")
        evidence = takes[picture]["evidence"] if picture else {}
        if u["previous_frame"]:
            previous = outputs[-1]
            index = int(media.probe(previous)[1]["nb_frames"]) - 1
            frame = boundary_image(shared, previous, index)
            expected = evidence.get("opening_sha256")
            mismatch = bool(master and expected != digest(frame))
            protected = "picture" in row["locks"] or "picture" in row["explicit"]
            if mismatch and not protected and (expected or row["conditional"]):
                if not expected:
                    raise ValueError(
                        "Missing opening evidence. Explicitly select or lock picture"
                    )
                master = None
                evidence = {}
                if "native" not in row["explicit"] and "native" not in row["locks"]:
                    native = None
            if not mismatch or master is None:
                opening = frame
        if master and evidence.get("clips"):
            first = evidence["clips"][0]
            start = first["opening"]
            if (
                start.get("status") == "verified"
                and start.get("path")
                and digest(start["path"]) == start["sha256"]
            ):
                opening = Path(start["path"])
        if not opening and u["request"] and not u["previous_frame"]:
            supplied = u["request"]["settings"].get("image_start")
            if supplied and (
                not master or digest(supplied) == evidence.get("opening_sha256")
            ):
                opening = Path(supplied)
        done = completed[len(entries)] if len(entries) < len(completed) else None
        if u["request"] and not master:
            if provider is None and not done:
                raise ValueError(
                    f"{u['id']} needs generation. Review plan and use --allow-provider"
                )
            row["work"] = "resolve new master"
            row["approval"] = "unapproved"
            row["selected"].pop("picture", None)
            if not native:
                row["selected"].pop("native", None)
        if done:
            src = Path(done["final"])
            if (
                done["id"] != u["id"]
                or digest(src) != done["sha256"]
                or (
                    done["master_sha256"]
                    and digest(done["master"]) != done["master_sha256"]
                )
            ):
                raise ValueError("Changed revision checkpoint")
            entry = done
        elif reuse and master:
            src = shared.stage(
                "retained",
                [evidence["edit_sha256"]],
                lambda tmp: shutil.copyfile(reuse, tmp / ("edit" + reuse.suffix)),
            )
            if digest(src) != evidence["edit_sha256"]:
                raise ValueError("Changed retained edit")
            d, f, w, h, a = media.info(src)
            q = u["finish"].get("qa", {})
            report_path = shared.stage(
                "revision_qa",
                [src, q, row["fingerprints"]["qa"]],
                lambda tmp: qa(tmp, src, (d, f, w, h, bool(a)), q),
            )
            entry = dict(
                id=u["id"],
                master=str(master),
                final=str(src),
                qa=str(report_path),
                manifest=evidence["manifest"],
                **({"steps": evidence["steps"]} if "steps" in evidence else {}),
            )
            if "visual" in u:
                # Inspect the retained edit without applying its repairs twice.
                inspect = dict(u, visual=dict(u["visual"], policy="report"))
                predecessor = (
                    outputs[-1]
                    if u["previous_frame"] and not u.get("expected", {}).get("changes")
                    else None
                )
                review_visual(shared, inspect, src, entry, predecessor)
        else:
            if u["models"] and reuse:
                verify_workers(config, u["models"])
            src, entry = render_unit(
                resolved,
                folder,
                provider,
                u,
                outputs,
                shared,
                cache,
                master=master,
                native=native,
            )
        if u["request"] and not master:
            path = Path(entry["master"])
            parts = ["picture"]
            if "soundtrack" not in resolved and media.info(path)[4]:
                parts.append("native")
            generated.append(
                dict(
                    run="revision-" + folder.name,
                    scene=u["id"],
                    attempt=0,
                    path=str(path),
                    sha256=digest(path),
                    components=parts,
                    evidence=dict(
                        opening_sha256=digest(opening) if opening else None,
                        manifest=entry["manifest"],
                    ),
                    findings=entry.get("findings", []),
                    verified=True,
                )
            )
        review, prior = continuity.assess(u, entry, src, prior, resolved.get("fps"))
        if outputs:
            joins.append(
                dict(
                    before=entries[-1]["id"],
                    after=u["id"],
                    transition=u["transition"],
                    opening_sha256=digest(opening) if opening else None,
                    protected_mismatch=mismatch and bool(master),
                    **seam(outputs[-1], src, opening),
                )
            )
        outputs.append(src)
        entries.append(
            dict(
                entry,
                final=str(src),
                continuity=review,
                sha256=digest(src),
                master_sha256=digest(entry["master"]) if entry.get("master") else None,
            )
        )
        if not done:
            write(checkpoint, entries)
    result = (
        assemble(cache, shared, resolved, outputs)
        if "fps" in resolved
        else {k: entries[0][k] for k in ("final", "qa", "manifest")}
    )
    verify(doc, check(doc), report["timeline"])
    for e in entries:
        if digest(e["final"]) != e["sha256"] or (
            e["master_sha256"] and digest(e["master"]) != e["master_sha256"]
        ):
            raise ValueError("Media changed before promotion")
    if generated:
        updated = state(doc, snap, generated=generated)["timeline"]
        verify(doc, check(doc), updated)
        for row, old in zip(updated, rows, strict=True):
            row["work"] = old["work"]
        rows = updated
        takes = catalog(doc)
    for row, e in zip(rows, entries, strict=True):
        if row["selected"].get("picture") and e["master_sha256"]:
            take = takes[row["selected"]["picture"]]
            index_key = fp(
                [
                    row["fingerprints"]["media"],
                    take["evidence"].get("opening_sha256"),
                    doc["tools"]["provider"],
                    doc["tools"]["overrides"],
                ]
            )
            write(
                root / "index" / index_key / (take["sha256"] + ".json"),
                dict(
                    sha256=take["sha256"],
                    path=take["path"],
                    run=take["run"],
                    attempt=take["attempt"],
                    opening_sha256=take["evidence"].get("opening_sha256"),
                    explicit="picture" in row["explicit"],
                ),
            )
    folder = media_folder(root, doc)
    export = dict(
        result,
        media_key=folder.name,
        sha256=digest(result["final"]),
        scenes=entries,
        joins=joins,
        timeline=rows,
    )
    write(folder / "media.json", export)
    return publish(root, doc, export, rows)
