"""Measured continuity signals. Findings use half-open scene frame intervals."""

import cv2
import numpy as np

from video_factory.images import read_image
from video_factory.providers.vision import crop, frames
from video_factory.storage import read, write

DEFAULTS = dict(
    background=0.4,
    camera=4,
    colour=14,
    exposure=20,
    flicker=9,
    boundary=26,
    drift=1.5,
    appearance=35,
)


def appearance(image):
    return cv2.resize(image, (16, 16), interpolation=cv2.INTER_AREA).astype(float)


def corners(image):
    """Sample outside the central subject area, independent of resolution."""
    reduced = cv2.resize(image, (40, 24), interpolation=cv2.INTER_AREA)
    return np.array(
        [
            np.median(reduced[y : y + 5, x : x + 8], axis=(0, 1))
            for y in (0, 19)
            for x in (0, 32)
        ]
    )


def scan(folder, src, count, unit, paths, errors, predecessor=None):
    cfg = unit["visual"]
    thresholds = DEFAULTS | cfg.get("thresholds", {})
    environment = None
    if "environment_asset" in cfg:
        reference = read_image(cfg["environment_asset"])
        if reference is None:
            raise ValueError("Unreadable environment reference")
        environment = corners(reference)
        thresholds.setdefault("environment", 45)
    cuts = set(cfg.get("cuts", []))
    intentional = set(unit.get("intentional", []))
    tracks = {
        t["id"]: read(paths[t["id"]]) for t in cfg.get("tracks", []) if t["id"] in paths
    }
    refs = {}
    for t in cfg.get("tracks", []):
        if "appearance_asset" in t:
            refs[t["id"]] = appearance(read_image(t["appearance_asset"]))
    findings = []
    peaks = {}
    tested = set()

    def check(kind, value, detail, action="review interval", start=None):
        tested.add(kind)
        peaks[kind] = max(peaks.get(kind, 0), float(value))
        if value > thresholds.get(kind, 0):
            findings.append(
                dict(
                    scene=unit["id"],
                    frames=[i if start is None else start, i + 1],
                    check=kind,
                    score=float(value),
                    evidence=detail,
                    suggested_repair=action,
                )
            )

    prev = last = None
    flicker = []
    for i, image in frames(src, 0, count, 1):
        reset = i == 0 or i in cuts or i in intentional
        light = any(a <= i <= b for a, b in cfg.get("lighting_changes", []))
        grey = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY).astype("f")
        free = np.ones(grey.shape, bool)
        if i == 0 and predecessor is not None:
            from video_factory.postprocessing.media import probe

            end = int(probe(predecessor)[1]["nb_frames"])
            prior = next(frames(predecessor, end - 1, end, 1))[1]
            previous_grey = cv2.cvtColor(
                cv2.resize(prior, (grey.shape[1], grey.shape[0])), cv2.COLOR_BGR2GRAY
            )
            check(
                "boundary",
                np.abs(previous_grey - grey).mean(),
                "previous scene final frame",
                "review continuation",
            )
        for name, rows in tracks.items():
            row = rows[i]
            if row["status"] == "unobserved":
                continue
            boxes = row["boxes"]
            info = dict(track=name, confidence=row["confidence"], boxes=boxes)
            check(
                "tracking_loss", int(not boxes), info, "reseed or review disappearance"
            )
            if not boxes:
                continue
            if row["method"] == "template":
                check("duplicate", len(boxes) - 1, info, "inspect extra matches")
            for box in boxes:
                crop(free, box)[:] = False
            if len(boxes) != 1:
                continue
            box = boxes[0]
            if not reset and len(rows[i - 1]["boxes"]) == 1:
                x, y, w, h = rows[i - 1]["boxes"][0]
                jump = np.hypot((box[0] - x) / w, (box[1] - y) / h)
                check("drift", jump, info, "reseed track", i - 1)
            if name in refs:
                check(
                    "appearance",
                    np.abs(appearance(crop(image, box)) - refs[name]).mean(),
                    info,
                    "review against canonical crop",
                )
        moving = any(a <= i <= b for a, b in unit.get("camera_moves", []))
        if environment is not None and not light and not moving:
            check(
                "environment",
                np.abs(corners(image) - environment).mean(),
                "mean absolute corner colour difference from reference",
                "review background and opening",
            )
        if reset or light or moving:
            anchor = grey
            anchor_free = free
            earlier = None
        mean = np.array(cv2.mean(image)[:3])
        if not reset:
            delta = mean - prev
            if i in unit.get("boundaries", []):
                check(
                    "boundary",
                    np.abs(grey - last).mean(),
                    "mean absolute luma delta",
                    "review continuation",
                    i - 1,
                )
            if not light:
                check(
                    "exposure",
                    abs(delta.mean()),
                    "mean channel change",
                    "stabilize brightness",
                    i - 1,
                )
                check(
                    "colour",
                    np.abs(delta - delta.mean()).max(),
                    "channel residual",
                    "stabilize chroma",
                    i - 1,
                )
                if earlier is not None:
                    pulse = np.maximum(
                        0, np.minimum(abs(delta), abs(earlier)) * (delta * earlier < 0)
                    ).mean()
                    flicker.append(float(pulse))
                    check(
                        "flicker",
                        pulse,
                        "reversing channel change",
                        "stabilize colour",
                        i - 2,
                    )
            if cfg.get("static") and not light and not moving:
                visible = free & anchor_free
                if visible.mean() > 0.2:
                    check(
                        "background",
                        (np.abs(grey - anchor)[visible] > 30).mean(),
                        "changed fraction outside tracks",
                        "review environment",
                        i - 1,
                    )
                    shift, response = cv2.phaseCorrelate(anchor, grey)
                    if (
                        response > 0.25
                        and np.isfinite(shift).all()
                        and anchor.std() > 2
                    ):
                        check(
                            "camera",
                            np.hypot(*shift),
                            dict(shift=shift, response=response),
                            "review framing",
                            i - 1,
                        )
            earlier = None if light else delta
        prev = mean
        last = grey
    result = folder / "visual.json"
    write(
        result,
        dict(
            scene=unit["id"],
            expected=unit.get("expected"),
            observed=paths,
            unavailable=errors,
            findings=findings,
            peaks=peaks,
            mean_flicker=float(np.mean(flicker)) if flicker else None,
            performed=sorted(tested),
            unverified=sorted(
                (
                    set(DEFAULTS)
                    | {"identity", "object_presence", "duplicate", "tracking_loss"}
                )
                - tested
            ),
            thresholds=thresholds,
        ),
    )
    return result
