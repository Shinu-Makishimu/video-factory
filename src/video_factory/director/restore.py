"""Return untouched parts of an edited picture to the pixels it was edited from."""

import cv2
import numpy as np

from video_factory.images import read_image, write_image

CHANGED = 14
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
    changed = (difference > CHANGED).astype(np.uint8)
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
