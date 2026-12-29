"""Opt-in continuity review. All frame intervals are half-open."""

import re
from itertools import groupby
from pathlib import Path

import cv2
import numpy as np

from video_factory.images import read_image
from video_factory.providers.vision import frames
from video_factory.qa import edited, lasting
from video_factory.qa.visual import corners
from video_factory.storage import digest, environment, read

OPENING = 0.6
# A take on a tripod measures a zoom of 1.00 and a shift of 0.00 of the width.
ZOOMED = 0.05
SHIFTED = 0.03
MATCHED = 25


def delta(a, b):
    return float(np.abs(a.astype(float) - b).mean())


def thumbnail(frame):
    return cv2.resize(frame, (64, 36), interpolation=cv2.INTER_AREA)


def references(unit):
    cfg = unit.get("visual", {})
    env = cfg.get("environment_asset")
    if not env or not unit["request"]:
        return []
    ref = corners(read_image(env))
    settings = unit["request"]["settings"]
    warnings = []
    for path in settings.get("image_refs", []) + [settings.get("image_start")]:
        if not path or path == env:
            continue
        image = read_image(path, cv2.IMREAD_UNCHANGED)
        if image is None or image.ndim != 3 or image.shape[2] != 3:
            continue
        score = delta(corners(image), ref)
        if score > cfg.get("thresholds", {}).get("environment", 45):
            warnings.append(dict(asset=path, corner_delta=score))
    return warnings


def incidents(findings):
    rows = []

    def key(f):
        e = f.get("evidence")
        return f["check"], (e.get("track") or "") if isinstance(e, dict) else ""

    for (kind, track), group in groupby(sorted(findings, key=key), key):
        row = None
        for finding in sorted(group, key=lambda f: f["frames"]):
            a, b = finding["frames"]
            if row is None or a > row["frames"][1]:
                row = dict(
                    check=kind,
                    track=track,
                    frames=[a, b],
                    peak=0,
                    count=0,
                    severity="review",
                )
                rows.append(row)
            row["frames"][1] = max(b, row["frames"][1])
            row["peak"] = max(row["peak"], finding["score"])
            row["count"] += 1
    return rows


def sustained(stream, unit, fps):
    cfg = unit["visual"]
    # A prop state transition does not reset the environment.
    resets = set(cfg.get("cuts", []))
    intervals = [*cfg.get("lighting_changes", []), *unit.get("camera_moves", [])]
    threshold = cfg.get("thresholds", {}).get("environment", 36)
    reference = corners(read_image(cfg["environment_asset"]))
    anchor = None
    start = None
    peak = 0
    rows = []

    def close(end):
        if start is not None and end - start >= max(2, round(fps * 0.5)):
            rows.append(
                dict(
                    check="environment_loss",
                    frames=[start, end],
                    peak=peak,
                    severity="blocking",
                )
            )

    for i, image in stream:
        skip = any(a <= i <= b for a, b in intervals)
        if skip or i in resets:
            close(i)
            start = anchor = None
            peak = 0
            if skip:
                continue
        now = corners(image)
        if anchor is None:
            anchor = now
        score = delta(now, reference)
        # Require both an off-reference palette and a change from the shot.
        widespread = (
            np.count_nonzero(np.abs(now - reference).mean(axis=1) > threshold / 2) >= 3
        )
        if widespread and score > threshold and delta(now, anchor) > threshold * 0.75:
            if start is None:
                start = i
            peak = max(peak, score)
        else:
            close(i)
            start = None
            peak = 0
    if start is not None:
        close(i + 1)
    return rows


def boundary(before, after, threshold):
    difference = np.abs(before.astype(float) - after)
    mean = float(difference.mean())
    # Compare fixed regions too. A subject can jump while most of the set stays still.
    tiles = difference.reshape(4, 9, 4, 16, 3).mean(axis=(1, 3, 4))
    peak = float(tiles.max())
    if mean > threshold or peak > 2.5 * threshold:
        return dict(
            check="same_location_cut",
            frames=[0, 1],
            peak=mean,
            region_peak=peak,
            region_index=int(tiles.argmax()),
            severity="review",
        )


def opening(picture, frame):
    """Correlate the layout of two pictures. 1 is the same picture, 0 is unrelated."""
    a, b = (
        cv2.GaussianBlur(
            cv2.resize(x, (160, 90), interpolation=cv2.INTER_AREA), (0, 0), 1.5
        )
        for x in (picture, frame)
    )
    a, b = (x.astype(float) - x.mean(axis=(0, 1)) for x in (a, b))
    energy = float(np.sqrt((a * a).sum() * (b * b).sum()))
    # A flat picture has no layout to compare.
    return float((a * b).sum()) / energy if energy > a.size else 1.0


def camera(before, after):
    """Return zoom and shift of the set, or None when too little of it is shared."""
    a, b = (
        cv2.cvtColor(
            cv2.resize(x, (768, 432), interpolation=cv2.INTER_AREA), cv2.COLOR_RGB2GRAY
        )
        for x in (before, after)
    )
    sift = cv2.SIFT_create(2500)
    (points, first), (others, second) = (sift.detectAndCompute(x, None) for x in (a, b))
    if first is None or second is None or len(second) < 2:
        return None
    pairs = [
        near
        for near, far in cv2.BFMatcher().knnMatch(first, second, k=2)
        if near.distance < 0.75 * far.distance
    ]
    if len(pairs) < MATCHED:
        return None
    # The set outvotes whoever moves in front of it.
    matrix, kept = cv2.estimateAffinePartial2D(
        np.float32([points[x.queryIdx].pt for x in pairs]),
        np.float32([others[x.trainIdx].pt for x in pairs]),
        method=cv2.RANSAC,
        ransacReprojThreshold=3,
    )
    if matrix is None or kept.sum() < MATCHED:
        return None
    centre = np.array([384, 216])
    shift = np.hypot(*(matrix @ [*centre, 1] - centre)) / 768
    return float(np.hypot(matrix[0, 0], matrix[1, 0])), float(shift)


def drift(src, n):
    """Find where a camera that must stand still has left its first framing."""
    base = None
    for i in sorted({min(2, n - 1), n // 8, n // 4, n // 2, 3 * n // 4, n - 1}):
        frame = next(frames(src, i, i + 1, 1))[1]
        if base is None:
            base = frame
            continue
        moved = camera(base, frame)
        if moved and (abs(moved[0] - 1) > ZOOMED or moved[1] > SHIFTED):
            return dict(
                check="camera_moved",
                frames=[i, i + 1],
                peak=round(max(abs(moved[0] - 1), moved[1]), 4),
                severity="blocking",
            )


def assess(unit, result, src, prior, rate=None):
    """Use rate for the episode clock. Scene frames keep their own rate."""
    qa = read(result["qa"])
    n = qa["frames"]
    fps = qa["fps"]
    cfg = unit.get("visual", {})
    rows = incidents(result.get("findings", []))
    location = unit.get("expected", {}).get("start", {}).get("location")
    if (
        prior is not None
        and location
        and location == prior[0]
        and not unit["expected"].get("changes")
    ):
        first = thumbnail(next(frames(src, 0, 1, 1))[1])
        finding = boundary(
            prior[1], first, cfg.get("thresholds", {}).get("boundary", 26)
        )
        if finding:
            rows.append(finding)
    start = (unit.get("request") or {}).get("settings", {}).get("image_start")
    if start:
        # The provider treats the picture as guidance and can leave it at once.
        i = min(2, n - 1)
        score = opening(read_image(start), next(frames(src, i, i + 1, 1))[1])
        if score < OPENING:
            rows.append(
                dict(
                    check="opening_lost",
                    frames=[0, i + 1],
                    peak=round(1 - score, 4),
                    severity="blocking",
                )
            )
    policy = None
    if unit.get("held_camera") and (finding := drift(src, n)):
        rows.append(finding)
    elif (
        unit.get("held_camera")
        and unit.get("lasting")
        and not unit.get("camera_moves")
        and not cfg.get("lighting_changes")
        and not cfg.get("cuts")
        and n >= lasting.MIN_FRAMES
    ):
        policy = unit["lasting"]
        rows.extend(lasting.inspect(src, n, policy))
    enabled = bool(cfg.get("static") and cfg.get("environment_asset"))
    if enabled:
        rows.extend(sustained(frames(src, 0, n, 1), unit, fps))
    base = unit.get("start_frame", 0) / (rate or fps)
    for row in rows:
        row["seconds"] = [round(base + i / fps, 4) for i in row["frames"]]
    end = unit.get("expected", {}).get("end", {}).get("location")
    tail = (end, thumbnail(next(frames(src, n - 1, n, 1))[1])) if end else None
    return dict(
        incidents=rows,
        environment_checked=enabled,
        lasting=policy,
        blocked=any(x["severity"] == "blocking" for x in rows),
    ), tail


def audit(run_id, output_dir=None):
    """Rescan selected scenes without generation, assembly or receipt writes."""
    if not re.fullmatch("[a-f0-9]{32}", run_id):
        raise ValueError("Invalid run ID")
    folder = environment()["runs"] / run_id
    status = read(folder / "status.json")
    if status["status"] not in ("completed", "blocked"):
        raise ValueError("Run has no finished edit")
    snapshot = read(folder / "plan.json")
    if any(digest(path) != sha for path, sha in snapshot["files"].items()):
        raise ValueError("Inputs changed since render")
    prior = None
    scenes = []
    for unit, entry in zip(
        snapshot["units"], status.get("scenes", [status]), strict=True
    ):
        if entry.get("id", unit["id"]) != unit["id"]:
            raise ValueError("Mismatched scene receipt")
        src = Path(edited(entry))
        report, prior = assess(unit, entry, src, prior, snapshot.get("fps"))
        scenes.append(
            dict(
                id=unit["id"],
                path=str(src),
                reference_warnings=references(unit),
                **report,
            )
        )
    report = dict(
        run_id=run_id,
        scenes=scenes,
        blocking_scenes=[s["id"] for s in scenes if s["blocked"]],
    )
    if output_dir is not None:
        from .replay import export

        report["review"] = export(
            output_dir, folder, snapshot, status, report, environment().get("outputs")
        )
    return report


def alternative(unit, attempt):
    def vary(clip):
        settings = clip["settings"]
        return dict(
            clip,
            settings=dict(
                settings, seed=(settings["seed"] + 104729 * attempt) % 2147483647
            ),
        )

    changed = dict(unit, request=vary(unit["request"]))
    if unit.get("continuations"):
        changed["continuations"] = [vary(c) for c in unit["continuations"]]
    return changed


def eligible(original, candidate, spoken=False):
    """Whether a retake is no worse than the original in every measured way.

    When speech is checked, a pause is no defect: a take that babbles has none.
    People may stand still for a moment, and that is better than a blocked take.
    """
    if (
        candidate["continuity"]["blocked"]
        or set(candidate.get("unavailable") or {})
        - set(original.get("unavailable") or {})
        or candidate.get("alignment")
    ):
        return False
    before, after = [read(x["qa"]) for x in (original, candidate)]

    def harmless(flag):
        # Some flags are a bare name without times.
        if flag[0] == "silence":
            return spoken
        return (
            flag[0] == "freeze"
            and flag[2] - flag[1] <= 1
            and original["continuity"]["blocked"]
        )

    if any(before[k] != after[k] for k in ("frames", "fps", "size")) or any(
        f not in before["flags"] and not harmless(f) for f in after["flags"]
    ):
        return False
    if any(
        (k in before) != (k in after) or abs(after.get(k, 0)) > 1 / after["fps"]
        for k in ("offset", "drift")
    ):
        return False
    return not any(
        x["check"] == "environment" for x in candidate["continuity"]["incidents"]
    )
