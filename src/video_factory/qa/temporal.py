"""Decoded containment, motion, timing and delivery checks."""

from pathlib import Path

import cv2
import numpy as np

from video_factory.audio.master import pcm_hash
from video_factory.images import read_image
from video_factory.postprocessing import media
from video_factory.postprocessing.regions import verify_timeline
from video_factory.qa import qa
from video_factory.storage import read, write


def check_mask(a, b, mask):
    if mask is None or mask.shape != a.shape[:2] or not mask.any():
        raise ValueError("Missing edit mask")
    if np.any(cv2.absdiff(a, b).max(2)[mask == 0]):
        raise ValueError("Pixel outside approved mask")


def sample(image):
    return cv2.resize(
        cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), (160, 90), interpolation=cv2.INTER_AREA
    ).astype("f")


def metrics(prev, current):
    velocity = float(abs(current - prev).mean())
    detail = float(cv2.Laplacian(current, cv2.CV_32F).var())
    shift, response = cv2.phaseCorrelate(prev, current)
    return dict(
        velocity=velocity,
        detail=detail,
        position=list(shift) if response > 0.2 else None,
    )


def compare(old, new, targets):
    checks = []
    for i in sorted(targets):
        if i - 1 not in old or i not in old:
            continue
        v, w = [metrics(data[i - 1], data[i]) for data in (old, new)]
        for data, out in ((old, v), (new, w)):
            if i - 2 in data:
                out["acceleration"] = float(
                    abs(data[i] - 2 * data[i - 1] + data[i - 2]).mean()
                )
        if w["velocity"] > max(8, v["velocity"] * 1.25 + 1) or w.get(
            "acceleration", 0
        ) > max(12, v.get("acceleration", 0) * 1.4 + 1):
            raise ValueError(f"Motion seam at {i}")
        if (
            w["velocity"] < 0.03
            and v["velocity"] > 1
            and np.std(old[i] - old[i - 1]) > 3
        ):
            raise ValueError(f"Frozen motion at {i}")
        if (
            v["position"]
            and w["position"]
            and np.linalg.norm(np.subtract(v["position"], w["position"])) > 3
            and v["velocity"] < 10
        ):
            raise ValueError(f"Position seam at {i}")
        if w["detail"] + 5 < v["detail"] * 0.6:
            raise ValueError(f"Lost detail at {i}")
        checks.append(dict(frame=i, before=v, after=w))
    return checks


def verify(folder, plan, items, path, delivery=False):
    src = Path(plan["source"])
    before = plan["before"]
    expected = media.info(src)
    out = folder / ("delivery-qa" if delivery else "master-qa")
    out.mkdir(exist_ok=True)
    after = read(qa(out, path, [*expected[:4], bool(expected[4])], {}))
    for k in ("fps", "size", "frames", "seconds", "offset", "drift"):
        if before.get(k) != after.get(k):
            raise ValueError(f"Changed {k}")
    if expected[4]:
        after["pcm"] = pcm_hash(path)
        if pcm_hash(src) != after["pcm"]:
            raise ValueError("Decoded audio changed")
    if any(x not in before["flags"] for x in after["flags"]):
        raise ValueError("New episode QA flags")
    allowed = {i for row in items for i in range(*row["output"])}
    context = {i for row in items for i in range(*row["context"])}
    targets = {i + j for i in allowed for j in range(-2, 4)}
    context.update(targets)
    old, new = {}, {}
    peaks = []

    def inspect(i, a, b):
        if delivery:
            value = cv2.PSNR(a, b)
            if value < 29:
                raise ValueError(f"Delivery detail regression at {i}")
            peaks.append(value)
        elif i in allowed:
            mask = read_image(str(folder / "masks" / f"{i}.png"), 0)
            check_mask(a, b, mask)
        elif not np.array_equal(a, b):
            raise ValueError(f"Outside interval at {i}")
        if i in context:
            old[i], new[i] = sample(a), sample(b)

    verify_timeline(
        folder / "master.mp4" if delivery else src, path, {}, before["frames"], inspect
    )
    checks = compare(old, new, targets)
    for row in items:
        if row["method"] != "plate" and not delivery:
            a, b = row["output"]

            def score(data):
                return sum(
                    float(abs(data[i] - data[i - 1]).mean()) for i in range(a, b + 1)
                )

            if score(new) >= score(old) * 0.8:
                raise ValueError("No measured local improvement")
    after.update(joins=checks, minimum_psnr=min(peaks) if peaks else None)
    write(out / "checks.json", after)
    return after
