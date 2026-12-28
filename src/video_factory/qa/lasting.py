"""Look for changes behind a passing foreground on a fixed set."""

import cv2
import numpy as np

SIDE = 384
SAMPLES = 41
STEP = 6
MIN_FRAMES = 9


def samples(src, n):
    """Decode forward once. Keep only small, smoothed luminance pictures."""
    cap = cv2.VideoCapture(str(src), cv2.CAP_FFMPEG, [cv2.CAP_PROP_N_THREADS, 2])
    wanted = np.linspace(0, n - 1, min(n, SAMPLES), dtype=int)
    images = []
    try:
        for i in range(n):
            if not cap.grab():
                raise ValueError(f"Missing frame {i}")
            if i != wanted[len(images)]:
                continue
            ok, frame = cap.retrieve()
            if not ok:
                raise ValueError(f"Missing frame {i}")
            h, w = frame.shape[:2]
            grid = [max(1, round(d * SIDE / max(h, w) / STEP)) for d in (w, h)]
            size = tuple(d * STEP for d in grid)
            small = cv2.resize(frame, size, interpolation=cv2.INTER_AREA)
            grey = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            images.append(cv2.GaussianBlur(grey, (7, 7), 1.3))
    finally:
        cap.release()
    return wanted, np.float32(images), (w / grid[0], h / grid[1])


def local(image):
    """Average overlapping patches on a coarse grid."""
    return cv2.blur(image, (3 * STEP, 3 * STEP))[STEP // 2 :: STEP, STEP // 2 :: STEP]


def variance(image):
    return np.maximum(local(image * image) - local(image) ** 2, 0)


def resting(images):
    return local(np.ptp(images, axis=0)) < 12


def passage(middle, a, b):
    """Require a third appearance, not just a fade between the two views."""
    opening = np.array([local(abs(x - a)) for x in middle])
    ending = np.array([local(abs(x - b)) for x in middle])
    difference = local(abs(a - b))
    away = np.minimum(opening, ending) > 22
    # A foreground of intermediate brightness can still cross adjacent patches.
    nearby = np.ones((7, 7), np.uint8)
    across = np.array(
        [cv2.dilate(mask.astype(np.uint8), nearby) for mask in away & (difference < 15)]
    )
    covered = away & ((opening + ending > difference + 22) | (across > 0))
    return difference, covered


def surroundings(region, difference, covered):
    """How much of the surrounding set returned, and did the cover pass over it?"""
    ring = cv2.dilate(region.astype(np.uint8), np.ones((9, 9), np.uint8)).astype(bool)
    ring &= ~region
    returned = ring & (difference < 15)
    same = returned.sum() / max(1, ring.sum())
    # A flash changes the whole neighbourhood at once. A passing edge sweeps it.
    patches = covered[:, returned]
    crossed = (patches.any(axis=0) & ~patches.all(axis=0)).sum()
    return same, crossed


def changes(images):
    """Compare local structure only where both ends have settled."""
    first, last = images[:3], images[-3:]
    a, b = first.mean(axis=0), last.mean(axis=0)
    before, after = variance(a), variance(b)
    # Centred difference over local energy. The floor discounts faint texture.
    score = variance(a - b) / (before + after + 64)
    changed = resting(first) & resting(last) & (score > 0.65)
    difference, covered = passage(images[3:-3], a, b)
    changed &= (before > 18**2) & (difference > 20)
    changed &= (covered[1:] & covered[:-1]).any(axis=0)
    return changed, score, after < before * 0.25, difference, covered


def inspect(src, n, policy):
    """Report a lasting change from the first evidence of cover through the end."""
    if n < MIN_FRAMES:
        return []
    indices, images, (dx, dy) = samples(src, n)
    changed, score, faded, difference, covered = changes(images)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(changed.astype(np.uint8))
    rows = []
    for label in range(1, count):
        x, y, w, h, area = map(int, stats[label])
        if area < 6:
            continue
        region = labels == label
        active = covered[:, region].mean(axis=1) >= 0.5
        times = np.flatnonzero(active[:-1] & active[1:])
        if not len(times):
            continue
        lost = faded[region].mean()
        same, crossed = surroundings(region, difference, covered[active])
        # A figure can come to rest on the set. Keep only substantial losses
        # for review when little of the surrounding set is visible again.
        if not crossed or (same < 0.7 and (lost < 0.45 or area < 24)):
            continue
        blocking = (
            policy == "strict"
            and lost > 0.8
            and area >= 12
            and same > 0.8
            and crossed >= 6
        )
        left, top = round(x * dx), round(y * dy)
        rows.append(
            dict(
                check="set_changed",
                frames=[int(indices[3 + times[0]]), n],
                box=[left, top, round((x + w) * dx) - left, round((y + h) * dy) - top],
                peak=round(float(score[region].max()), 4),
                severity="blocking" if blocking else "review",
            )
        )
    return rows
