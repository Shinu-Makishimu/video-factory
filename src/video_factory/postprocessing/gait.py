"""Estimate planted feet from camera-relative motion."""

import cv2
import numpy as np


def flow(before, after):
    """Remove the dominant camera transform from a regular grid of tracks."""
    y, x = np.mgrid[3 : before.shape[0] : 6, 3 : before.shape[1] : 6]
    points = np.column_stack((x.ravel(), y.ravel())).astype(np.float32)
    moved, ok, error = cv2.calcOpticalFlowPyrLK(
        before, after, points, None, winSize=(15, 15), maxLevel=2
    )
    good = (ok.ravel() > 0) & (error.ravel() < 24)
    if good.sum() < 8:
        return np.zeros((*x.shape, 2), np.float32)
    camera, mask = cv2.estimateAffinePartial2D(
        points[good], moved[good], ransacReprojThreshold=0.6
    )
    if good.mean() < 0.15 or camera is None or mask.mean() < 0.45:
        background = points
    else:
        background = cv2.transform(points[:, None], camera)[:, 0]
    return np.where(good[:, None], moved - background, 0).reshape(*x.shape, 2)


def motion(path, start, end):
    cap = cv2.VideoCapture(str(path), cv2.CAP_FFMPEG, [cv2.CAP_PROP_N_THREADS, 1])
    try:
        if start and not cap.set(cv2.CAP_PROP_POS_FRAMES, start):
            return
        previous = None
        for _ in range(start, end):
            ok, frame = cap.read()
            if not ok:
                break
            scale = min(1, 576 / max(frame.shape[:2]))
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            small = cv2.resize(
                gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA
            )
            if previous is not None:
                yield flow(previous, small)
            previous = small
    finally:
        cap.release()


def boxes(fields, radius):
    """Follow the dominant moving region, ignoring competing figures."""
    speed = np.linalg.norm(fields, axis=3)
    previous = None
    for i in range(len(fields)):
        active = speed[max(0, i - radius) : i + radius + 1] > 0.85
        region = (active.mean(axis=0) > 0.27).astype(np.uint8)
        joined = cv2.morphologyEx(region, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
        stats = cv2.connectedComponentsWithStats(joined)[2][1:]
        figures = sorted(
            (
                s
                for s in stats
                if s[3] >= 8
                and 4 <= s[2] <= 1.6 * s[3]
                and s[4] >= 16
                and s[1] + s[3] < len(region)
            ),
            key=lambda box: box[-1],
            reverse=True,
        )
        if not figures or (len(figures) > 1 and figures[1][-1] > 0.65 * figures[0][-1]):
            previous = None
            yield None
            continue
        x, y, w, h, _ = figures[0]
        center = np.array([x + w / 2, y + h / 2])
        jump = previous is not None and np.linalg.norm(center - previous) > h / 2
        previous = center
        yield None if jump else figures[0]


def signals(fields, radius):
    """Measure torso descent and the faster tracks under each hip."""
    for field, box in zip(fields, boxes(fields, radius)):
        if box is None:
            yield np.nan, np.nan, np.nan
            continue
        x, y, w, h, _ = box
        body = field[y : y + h, x : x + w]
        upper = body[: h // 2, w // 5 : w - w // 5]
        moving = upper[np.linalg.norm(upper, axis=2) > 0.05]
        bob = np.median(moving[:, 1]) if len(moving) >= 4 else 0
        feet = np.linalg.norm(body[int(0.74 * h) :], axis=2)
        left, right = np.array_split(feet, 2, axis=1)
        yield bob, np.percentile(left, 85), np.percentile(right, 85)


def candidates(values, fps):
    """Require a swing followed by a planted foot near a downward bob."""
    bob = values[:, 0]
    feet = values[:, 1:]
    radius = max(2, round(0.13 * fps))
    swing = max(radius, round(0.32 * fps))
    for i in range(radius, len(bob) - radius):
        if (
            not np.isfinite(bob[i])
            or bob[i] < 0.32
            or bob[i] < np.nanmax(bob[i - radius : i + radius + 1])
        ):
            continue
        before = feet[max(0, i - swing) : i]
        speeds = np.nanmax(before, axis=0) if np.isfinite(before).any() else [0, 0]
        side = int(np.argmax(speeds))
        peak = speeds[side]
        if peak < max(1.2, 1.2 * speeds[1 - side]):
            continue
        stop = np.flatnonzero(feet[i : i + radius + 2, side] < min(1.2, peak * 0.45))
        if len(stop) and np.any(bob[i : i + radius + 2] < 0):
            yield i + max(1, int(stop[0])), side


def anchors(values, fps):
    """Keep only regular runs with alternating support."""
    events = list(candidates(values, fps))
    found = set()
    for (a, first), (b, middle), (c, last) in zip(events, events[1:], events[2:]):
        if (
            first == last != middle
            and 0.25 * fps <= b - a <= 0.85 * fps
            and abs(c - 2 * b + a) <= 0.25 * (b - a)
        ):
            found.update([a, b, c])
    return sorted(found)


def weak_contact(values, expected, period):
    """Look for a body reversal and a slowing foot near one predicted beat."""
    radius = max(1, round(period / 4))
    center = round(expected)
    bob = values[:, 0]
    for i in sorted(
        range(center - radius, center + radius + 1),
        key=lambda frame: abs(frame - expected),
    ):
        if not (bob[i - 1] > 0 >= bob[i]):
            continue
        swing = values[i - round(period * 0.8) : i]
        if not np.isfinite(swing).all() or swing[:, 0].max() < 0.2:
            continue
        peaks = swing[:, 1:].max(axis=0)
        side = int(peaks.argmax())
        if peaks[side] < max(0.65, 1.1 * peaks[1 - side]):
            continue
        if np.any(values[i - 1 : i + radius, side + 1] < 0.55 * peaks[side]):
            return i


def interpolate(values, found):
    """Bridge only a fully supported gap between runs of similar cadence."""
    for i in range(2, len(found) - 3):
        a, b = found[i : i + 2]
        intervals = np.diff(found[i - 2 : i + 4])
        neighbors = intervals[[0, 1, 3, 4]]
        period = np.median(neighbors)
        if np.max(abs(neighbors - period)) > 0.25 * period:
            continue
        if not np.isfinite(values[a:b]).all():
            continue
        # A change of support can be ambiguous. Check both nearby beat counts.
        for count in sorted(range(2, 8), key=lambda n: abs((b - a) / n - period)):
            step = (b - a) / count
            if abs(step - period) > 0.2 * period:
                continue
            gap = [weak_contact(values, a + j * step, step) for j in range(1, count)]
            if (
                None not in gap
                and np.max(abs(np.diff([a, *gap, b]) - step)) <= 0.3 * step
            ):
                yield from gap
                break


def detect(path, start, end, fps):
    """Return all contacts and the subset inferred between reliable runs."""
    fields = np.array(list(motion(path, start, end)))
    if not len(fields) or len(fields) != end - start - 1:
        return [], []
    values = np.array(list(signals(fields, round(0.24 * fps))))
    found = anchors(values, fps)
    inferred = list(interpolate(values, found))
    return sorted(start + i for i in found + inferred), [start + i for i in inferred]


def contacts(path, start, end, fps):
    return detect(path, start, end, fps)[0]
