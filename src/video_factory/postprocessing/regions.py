"""Stream lossless candidates, preserving the source audio packets."""

import subprocess
from collections import deque
from fractions import Fraction

import cv2
import numpy as np

from video_factory.images import read_image
from video_factory.postprocessing import media
from video_factory.providers.vision import crop, frames, match
from video_factory.storage import read, write


def encode(path, src, images, count, size=None, audio=True):
    _, v, _ = media.probe(src)
    w, h = size or (v["width"], v["height"])
    cmd = [
        "ffmpeg",
        "-nostdin",
        "-v",
        "error",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "bgr24",
        "-s",
        f"{w}x{h}",
        "-r",
        v["avg_frame_rate"],
        "-i",
        "-",
    ]
    if audio:
        cmd += ["-i", str(src), "-map", "0:v", "-map", "1:a?", "-c:a", "copy"]
    cmd += ["-c:v", "libx264rgb", "-crf", "0", "-preset", "veryfast", str(path)]
    n = 0
    with subprocess.Popen(cmd, stdin=subprocess.PIPE) as proc:
        with proc.stdin:
            for image in images:
                if image.shape != (h, w, 3) or image.dtype != np.uint8:
                    raise ValueError("Candidate geometry mismatch")
                proc.stdin.write(image.tobytes())
                n += 1
        if proc.wait() or n != count:
            raise ValueError("Candidate frame count mismatch")
    return path


def verify_timeline(src, candidate, rule, count, inspect=None):
    """Reject retiming, outside edits and severe detail loss."""

    def times(path):
        cmd = [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "frame=best_effort_timestamp_time",
            "-of",
            "csv=p=0",
            str(path),
        ]
        return [
            float(s.split(",")[0])
            for s in subprocess.check_output(cmd, text=True).splitlines()
            if s and s[0] in "-0123456789"
        ]

    original, output = times(src), times(candidate)
    if len(original) != count or original != output:
        raise ValueError("Presentation timestamps changed")
    for (i, a), (_, b) in zip(
        frames(src, 0, count, 1), frames(candidate, 0, count, 1), strict=True
    ):
        if inspect is not None:
            inspect(i, a, b)
            continue
        if not rule["start"] <= i < rule["end"]:
            if not np.array_equal(a, b):
                raise ValueError("Edit leaked outside interval")
        else:

            def detail(image):
                return cv2.Laplacian(
                    cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), cv2.CV_32F
                ).var()

            if detail(b) + 1 < detail(a) * 0.65:
                raise ValueError("Severe loss of frame detail")


def blend(image, box, edit, mask, previous=None, edge=5):
    base = crop(image, box)
    if base.shape != edit.shape or mask.shape != base.shape[:2]:
        raise ValueError("Mask geometry mismatch")
    active = (mask > 0).astype(np.uint8)
    dist = cv2.distanceTransform(np.pad(active, 1), cv2.DIST_L2, 3)[1:-1, 1:-1]
    alpha = mask.astype("f") / 255
    if previous is not None:
        alpha = (alpha * 0.7 + previous * 0.3) * active
    weight = (alpha * np.minimum(1, dist / edge))[:, :, None]
    base[:] = np.rint(base * (1 - weight) + edit * weight).clip(0, 255)
    return alpha


def stabilize(src, count, rule, cuts, protected, index=None):
    rows = read(index) if index else None
    alpha = None
    history = deque(maxlen=rule.get("smoothing", 5))
    for i, image in frames(src, 0, count, 1):
        if i in cuts:
            history.clear()
            alpha = None
        if rule["start"] <= i < rule["end"] and not any(
            a <= i < b for a, b in protected
        ):
            box = rule.get("box", [0, 0, image.shape[1], image.shape[0]])
            mask = None
            if rows is not None:
                row = rows[i]
                if row["status"] != "detected" or len(row["boxes"]) != 1:
                    raise ValueError(f"Missing or ambiguous mask at {i}")
                box = row["boxes"][0]
                mask = crop(read_image(str(index.parent / row["path"]), 0), box)
                if alpha is not None and alpha.shape != mask.shape:
                    alpha = cv2.resize(alpha, tuple(box[2:]))
            region = crop(image, box)
            mean = np.array(cv2.mean(region, mask=mask)[:3])
            history.append(mean)
            shift = (np.mean(history, axis=0) - mean) * rule.get("strength", 0.65)
            edit = np.rint(region + shift).clip(0, 255).astype(np.uint8)
            if mask is not None:
                alpha = blend(image, box, edit, mask, alpha)
            elif "box" in rule:
                blend(image, box, edit, np.full(region.shape[:2], 255, np.uint8))
            else:
                image[:] = edit
        else:
            history.clear()
            alpha = None
        yield image


class AlignmentError(ValueError):
    pass


def locate(image, template, last):
    boxes = match(image, template, 0.90)
    if len(boxes) != 1 or np.std(cv2.cvtColor(template, cv2.COLOR_BGR2GRAY)) < 5:
        raise AlignmentError("Missing or ambiguous face context")
    x, y, w, h = boxes[0]
    if abs(x - last[0]) > w * 0.35 or abs(y - last[1]) > h * 0.35:
        raise AlignmentError("Face jump")
    return boxes[0]


def align(source, edit, roi):
    # Register surrounding context only. Mouth motion is not a landmark.
    mask = np.full(source.shape[:2], 255, np.uint8)
    crop(mask, roi)[:] = 0
    a, b = [cv2.cvtColor(im, cv2.COLOR_BGR2GRAY) for im in (source, edit)]
    try:
        score, warp = cv2.findTransformECC(
            a, b, np.eye(2, 3, dtype="f"), cv2.MOTION_TRANSLATION, (3, 30, 0.001), mask
        )
    except cv2.error as exc:
        raise AlignmentError("Context registration failed") from exc
    if (
        not np.isfinite(score)
        or score < 0.88
        or np.linalg.norm(warp[:, 2]) > min(4, roi[3] / 4)
    ):
        raise AlignmentError("Weak or displaced registration")
    return cv2.warpAffine(
        edit,
        warp,
        (a.shape[1], a.shape[0]),
        flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
        borderMode=cv2.BORDER_REPLICATE,
    )


def tracked(folder, src, face, mouth, start, end, side, render):
    _, v, _ = media.probe(src)
    fps = float(Fraction(v["avg_frame_rate"]))
    count = int(v["nb_frames"])
    first, stop = round(start * fps), min(count, round(end * fps))
    x, y, w, h = face
    roi = [mouth[0] - x, mouth[1] - y, *mouth[2:]]
    boxes = []

    def extracts():
        last = face
        for i, image in frames(src, first, stop, 1):
            if i == first:
                template = crop(image, face).copy()
                crop(template, roi)
            last = locate(image, template, last)
            # Reject a changing pose even if the bounding box still matches.
            align(template, crop(image, last), roi)
            boxes.append(last)
            yield cv2.resize(crop(image, last), (side, side))

    def composite(generated):
        _, g, _ = media.probe(generated)
        stream = frames(generated, 0, int(g["nb_frames"]), 1)
        k = -1
        alpha = None
        for i, image in frames(src, 0, count, 1):
            if first <= i < stop:
                target = round((i - first) * 25 / fps)
                while k < target:
                    pair = next(stream, None)
                    if pair is None:
                        raise AlignmentError("Short facial repair")
                    k, edit = pair
                base = crop(image, boxes[i - first])
                aligned = align(base, cv2.resize(edit, (w, h)), roi)
                mask = np.zeros((h, w), np.uint8)
                crop(mask, roi)[:] = 255
                alpha = blend(image, boxes[i - first], aligned, mask, alpha)
            yield image

    try:
        if first >= stop or min(x, y) < 0 or x + w > v["width"] or y + h > v["height"]:
            raise AlignmentError("Invalid face interval or crop")
        guide = encode(
            folder / "moving.mp4", src, extracts(), stop - first, (side, side), False
        )
        generated = render(guide)
        if media.info(generated)[1] != 25:
            raise AlignmentError("Unexpected guide rate")
        result = encode(
            folder / "tracked.mp4", src, composite(generated), count, audio=False
        )
        write(folder / "track.json", dict(first=first, boxes=boxes))
        return result
    except (AlignmentError, cv2.error) as exc:
        write(
            folder / "warning.json",
            dict(
                check="facial_alignment",
                frames=[first, stop],
                score=0,
                evidence=str(exc),
                suggested_repair="review face crop and landmarks",
            ),
        )
        from shutil import copyfile

        return copyfile(src, folder / "retained.mp4")
