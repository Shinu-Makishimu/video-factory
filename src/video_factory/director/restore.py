"""Return untouched parts of an edited picture to the pixels it was edited from."""

import cv2
import numpy as np

from video_factory.images import read_image, write_image

CHANGED = 14
RECOLOURED = 22
ALIKE = 0.7
WIDEST = 0.8


def tone(edited, base, still, sigma):
    """Undo the global tone shift of the edit, measured where nothing moved."""
    result = edited.copy()
    # Compare blurred pictures. An edit also sharpens, which is not a tone shift.
    source, wanted = soft(edited, sigma), soft(base, sigma)
    for c in range(3):
        a, b = source[..., c][still], wanted[..., c][still]
        gain = float(np.clip(b.std() / max(a.std(), 1), 0.6, 1.4))
        result[..., c] = (edited[..., c] - a.mean()) * gain + b.mean()
    return np.clip(result, 0, 255)


def soft(image, sigma):
    return cv2.GaussianBlur(image, (0, 0), sigma)


def likeness(first, second, sigma):
    """Correlate local structure. More contrast or sharpness keeps the value high."""
    a, b = (soft(x, 1.2).mean(axis=2) for x in (first, second))
    mean_a, mean_b = soft(a, sigma), soft(b, sigma)
    spread_a = np.maximum(soft(a * a, sigma) - mean_a**2, 4)
    spread_b = np.maximum(soft(b * b, sigma) - mean_b**2, 4)
    return (soft(a * b, sigma) - mean_a * mean_b) / np.sqrt(spread_a * spread_b)


def restore(base_path, edited_path, target):
    """Save the composite. Return the changed share, or None if the framing moved."""
    base = read_image(base_path).astype(np.float32)
    edited = read_image(edited_path).astype(np.float32)
    if base.shape != edited.shape:
        raise ValueError("An edit must keep the picture size")
    sigma = base.shape[1] / 170
    difference = np.abs(soft(edited, sigma) - soft(base, sigma)).max(axis=2)
    still = difference <= np.quantile(difference, 0.5)
    matched = tone(edited, base, still, sigma)
    difference = np.abs(soft(matched, sigma) - soft(base, sigma)).max(axis=2)
    # A sharpened texture differs but keeps its structure. A new object does not.
    other = likeness(base, matched, sigma * 2) < ALIKE
    wide = np.abs(soft(matched, sigma * 3) - soft(base, sigma * 3)).max(axis=2)
    changed = (difference > CHANGED) & (other | (wide > RECOLOURED))
    changed = changed.astype(np.uint8)
    changed = cv2.morphologyEx(changed, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    size = round(base.shape[1] / 28) | 1
    disc = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))
    changed = cv2.morphologyEx(changed, cv2.MORPH_CLOSE, disc)
    changed = cv2.dilate(changed, disc)
    share = float(changed.mean())
    if share > WIDEST:
        write_image(target, matched.astype(np.uint8))
        return None
    alpha = soft(changed.astype(np.float32), size / 5)[..., None]
    write_image(target, (matched * alpha + base * (1 - alpha)).round().astype(np.uint8))
    return share
