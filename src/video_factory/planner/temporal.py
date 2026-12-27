"""Bind saved QA to the actual edit, without invoking the renderer."""

from collections import defaultdict
from pathlib import Path

import cv2
import numpy as np

from video_factory.images import read_image
from video_factory.postprocessing import fingerprint
from video_factory.providers.vision import crop, frames
from video_factory.qa import edited
from video_factory.qa.visual import corners
from video_factory.storage import digest, read


def receipt(path, source=None):
    path = Path(path)
    record = read(path.parent / "stage.json")
    if Path(record["path"]) != path or digest(path) != record["sha256"]:
        raise ValueError(f"Stale artifact {path}")
    if source:
        inputs = record["inputs"].copy()
        if Path(inputs[0]) != source:
            raise ValueError(f"Unrelated evidence {path}")
        inputs[0] = source
        if record["stage"] == "observations":
            inputs[3] = list(map(Path, inputs[3]))
        if record["stage"] == "continuity" and inputs[-2]:
            inputs[-2] = Path(inputs[-2])
        if record["key"] != fingerprint([record["wangp"], record["versions"], inputs]):
            raise ValueError(f"Stale evidence {path}")
    return record


def timeline(units, count):
    cursor = 0
    edits = []
    for unit in units:
        n = unit.get("frames", count)
        start = unit.get("source_start_frame", 0)
        if unit.get("start_frame", cursor) != cursor or n <= 0 or start < 0:
            raise ValueError("Ambiguous edit")
        edits.append(
            dict(
                scene=unit["id"], source=[start, start + n], output=[cursor, cursor + n]
            )
        )
        cursor += n
    if cursor != count:
        raise ValueError("Incomplete timeline")
    return edits


def map_range(edit, a, b):
    left, right = edit["output"]
    start = edit["source"][0]
    if not left <= a < b <= right:
        raise ValueError("Interval crosses edit")
    return [start + a - left, start + b - left]


def group(findings):
    buckets = defaultdict(list)
    for f in findings:
        detail = f.get("evidence")
        subject = detail.get("track") if isinstance(detail, dict) else None
        kind = f["check"]
        region = (
            "audio"
            if kind in ("silence", "clipping", "av_sync")
            else "subject"
            if subject
            else "background"
            if kind in ("environment", "background", "camera")
            else "frame"
        )
        buckets[(region, subject)].append(f)
    for (region, subject), items in buckets.items():
        end = -1
        row = None
        for f in sorted(items, key=lambda x: x["frames"]):
            a, b = f["frames"]
            if a > end:
                if row:
                    yield row
                row = dict(region=region, subject=subject, frames=[a, b], evidence=[])
                end = b
            end = max(end, b)
            row["frames"][1] = end
            row["evidence"].append(f)
        yield row


def reacquire(src, index, a, b, left, right):
    """Independent matches from both visible anchors. Never infer absence."""
    if a <= left or b >= right:
        return "insufficient paired anchors"
    templates = []
    for i in (a - 1, b):
        boxes = index[i]["boxes"]
        if len(boxes) != 1:
            return "ambiguous anchors"
        templates.append(crop(next(frames(src, i, i + 1, 1))[1], boxes[0]))
    for _, image in frames(src, a, b, 1):
        points = []
        for patch in templates:
            if patch.std() < 4:
                return "low texture"
            _, score, _, point = cv2.minMaxLoc(
                cv2.matchTemplate(image, patch, cv2.TM_CCOEFF_NORMED)
            )
            if score < 0.85:
                return "unconfirmed occlusion or exit"
            points.append(point)
        if np.linalg.norm(np.subtract(*points)) > min(templates[0].shape[:2]) * 0.15:
            return "conflicting tracks"
    return "reacquired from both directions"


def plate_loss(src, unit, n, rate):
    cfg = unit.get("visual", {})
    asset = cfg.get("environment_asset")
    if (
        not asset
        or not cfg.get("static")
        or unit.get("camera_moves")
        or cfg.get("lighting_changes")
        or cfg.get("cuts")
    ):
        return None
    if digest(asset) != cfg.get("sha256"):
        raise ValueError("Stale environment reference")
    ref = corners(read_image(asset))
    scores = []
    for _, image in frames(src, 0, n, 1):
        values = corners(image)
        scores.append(
            [float(abs(values - ref).mean()), float(values.std(axis=0).mean())]
        )
    scores = np.array(scores)
    # A textured reference vanishes abruptly and a neutral matte persists.
    bad = (scores[:, 0] > 30) & (scores[:, 1] < 14)
    a = int(np.argmax(bad))
    if (
        a < rate / 2
        or n - a < rate / 2
        or not bad[a:].all()
        or a in unit.get("intentional", [])
    ):
        return None
    before = scores[a - round(rate / 2) : a]
    if before[:, 0].max() > 23 or before[:, 1].min() < 21:
        return None
    return dict(
        check="plate_loss",
        frames=[a, n],
        evidence=dict(
            reference=asset,
            healthy=before.mean(0).tolist(),
            damaged=scores[a:].mean(0).tolist(),
        ),
    )


def build(folder):
    status = read(folder / "status.json")
    plan = read(folder / "plan.json")
    if status["status"] != "completed" or status["run_id"] != folder.name:
        raise ValueError("Expected a completed run")
    final = Path(status["final"])
    master = receipt(final)
    receipt(status["qa"], final)
    tech = read(status["qa"])
    rate = tech["fps"]
    edits = timeline(plan["units"], tech["frames"])
    scenes = status.get("scenes", [status])
    cuts = [None]
    if "scenes" in status:
        cuts = read(status["manifest"])["cuts"]
        paths, wav, fps = master["inputs"]
        if (
            paths != cuts
            or fps != rate
            or master["key"]
            != fingerprint(
                [
                    master["wangp"],
                    master["versions"],
                    [list(map(Path, cuts)), Path(wav) if wav else None, fps],
                ]
            )
        ):
            raise ValueError("Stale episode edit")
    decisions = []
    flags = []
    for flag in tech["flags"]:
        if len(flag) == 3:
            flags.append(
                dict(
                    check=flag[0],
                    frames=[round(t * rate) for t in flag[1:]],
                    evidence=flag,
                )
            )
        else:
            decisions.append(
                dict(reason="untimed QA", evidence=[flag], status="NEEDS_REVIEW")
            )
    for unit, scene, edit, cut in zip(plan["units"], scenes, edits, cuts, strict=True):
        src = Path(edited(scene))
        edit.update(path=str(src), sha256=receipt(src)["sha256"])
        start, stop = edit["output"]
        offset = edit["source"][0]
        n = stop - start
        if scene.get("id", unit["id"]) != unit["id"]:
            raise ValueError("Ambiguous scene")
        if cut:
            params = receipt(cut, src)["inputs"]
            if params[1:5] != [n, rate, *tech["size"]] or offset:
                raise ValueError("Unsupported cut mapping")
        local = read(scene["qa"])
        receipt(scene["qa"], Path(scene["final"]))
        if local["fps"] != rate or local["frames"] < offset + n:
            raise ValueError("Ambiguous resampling or padding")
        cfg = unit.get("visual", {})
        bounds = sorted(
            {
                0,
                n,
                *[
                    x - offset
                    for x in cfg.get("cuts", []) + unit.get("intentional", [])
                    if offset < x < offset + n
                ],
            }
        )
        protected = cfg.get("lighting_changes", []) + unit.get("camera_moves", [])
        edit.update(boundaries=bounds, protected=protected, intent=unit.get("expected"))
        evidence = []
        tracks = {}
        if "visual_qa" in scene:
            path = scene["visual_qa"]
            inputs = receipt(path, src)["inputs"]
            report = read(path)
            if (
                inputs[3:7]
                != [
                    unit.get(k)
                    for k in ("expected", "boundaries", "intentional", "camera_moves")
                ]
                or inputs[1:3] != [unit["id"], cfg]
                or report["scene"] != unit["id"]
                or report["findings"] != scene["findings"]
            ):
                raise ValueError("Stale visual report")
            for name, index in report["observed"].items():
                if name == "$depth":
                    continue
                receipt(index, src)
                tracks[name] = read(index)
            edit.update(visual=path, unavailable=report["unavailable"])
            evidence.extend(report["findings"])
        for issue in scene.get("alignment", []):
            decisions.append(
                dict(
                    scene=unit["id"],
                    evidence=[issue],
                    status="NEEDS_REVIEW",
                    reason="mouth landmarks and speech alignment required",
                )
            )
        for f in flags:
            a, b = f["frames"]
            if a < stop and start < b:
                evidence.append(
                    dict(f, frames=map_range(edit, max(a, start), min(b, stop)))
                )
        if cut:
            for flag in local["flags"]:
                if len(flag) == 3:
                    evidence.append(
                        dict(
                            check=flag[0],
                            frames=[round(t * rate) for t in flag[1:]],
                            evidence=flag,
                        )
                    )
        if not offset and any(
            f["check"] in ("environment", "exposure", "background") for f in evidence
        ):
            loss = plate_loss(src, unit, n, rate)
            if loss:
                evidence.append(loss)
        # Split evidence at every declared shot boundary before grouping.
        for left, right in zip(bounds, bounds[1:]):
            findings = []
            for f in evidence:
                a, b = f["frames"]
                if not 0 <= a < b <= local["frames"]:
                    raise ValueError("Invalid QA interval")
                a, b = max(left, a - offset), min(right, b - offset)
                if a < b:
                    findings.append(dict(f, frames=[a, b]))
            for row in group(findings):
                a, b = row.pop("frames")
                kinds = {f["check"] for f in row["evidence"]}
                method = None
                why = (
                    "insufficient motion or identity evidence for local reconstruction"
                )
                state = "NEEDS_REVIEW"
                if "plate_loss" in kinds:
                    method = "plate"
                    a, b = next(
                        f["frames"]
                        for f in row["evidence"]
                        if f["check"] == "plate_loss"
                    )
                    row["reference"] = cfg["environment_asset"]
                    row["anchor"] = (
                        next(
                            f["frames"][0]
                            for f in evidence
                            if f["check"] == "plate_loss"
                        )
                        + start
                        - 1
                    )
                elif kinds == {"cut"} or a == left and "cut" in kinds:
                    state, why = "skipped", "protect cut"
                elif "tracking_loss" in kinds and row["subject"] in tracks:
                    why = reacquire(
                        src,
                        tracks[row["subject"]],
                        a + offset,
                        b + offset,
                        left + offset,
                        right + offset,
                    )
                    if why.startswith("reacquired"):
                        state = "skipped"
                elif "flicker" in kinds and b - a == 3:
                    method = "colour"
                    a, b = a + 1, b - 1
                elif kinds & {"black", "white"} and b - a <= 2 and "flash" not in kinds:
                    method = "interpolate"
                elif kinds == {"camera"} and b - a == 2 and cfg.get("static"):
                    method = "jolt"
                    a += 1
                elif "camera" in kinds:
                    why = "sustained motion or unsafe borders"
                elif "flash" in kinds:
                    why = "possible intentional flash"
                elif "duplicate" in kinds:
                    why = "ambiguous foreground, masked inpainting unavailable"
                if method and (
                    any(x < b + offset and y >= a + offset for x, y in protected)
                    or (
                        method != "plate"
                        and (a - left < 2 or right - b < 2 or kinds & {"flash", "cut"})
                    )
                ):
                    method = None
                    why = "protected action, cut or missing handles"
                if method:
                    state, why = (
                        "planned",
                        "reference-supported preview"
                        if method == "plate"
                        else "verify bidirectional agreement",
                    )
                pad = round(rate * 0.75)
                row.update(
                    scene=unit["id"],
                    source=map_range(edit, start + a, start + b),
                    output=[start + a, start + b],
                    context=[start + max(left, a - pad), start + min(right, b + pad)],
                    method=method,
                    confidence="provisional" if method else "unconfirmed",
                    status=state,
                    reason=why,
                    attempt_limit=int(bool(method)),
                )
                decisions.append(row)
    return dict(
        version="7.4",
        plan_sha256=digest(folder / "plan.json"),
        source=str(final),
        sha256=master["sha256"],
        before=tech,
        edits=edits,
        decisions=decisions,
    )
