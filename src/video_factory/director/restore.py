"""Return untouched parts of an edited picture to the pixels it was edited from."""

import cv2
import numpy as np

from video_factory.images import read_image, write_image

CHANGED = 14
FAINT = 9
SOLID = 12
RELIT = 50
RECOLOURED = 0.05
ALIKE = 0.7
SPECK = 0.04
REACH = 0.12
WIDEST = 0.8
# Good edits keep the calmer part of the picture within 11 levels of the base.
REDRAWN = 12.5


def tone(edited, base, still, sigma):
    """Undo the global tone shift of the edit, measured where nothing moved."""
    result = edited.copy()
    # Compare blurred pictures. An edit also sharpens, which is not a tone shift.
    source, wanted = soft(edited, sigma), soft(base, sigma)
    for c in range(3):
        a, b = source[..., c][still], wanted[..., c][still]
        gain = float(np.clip(max(b.std(), 1) / max(a.std(), 1), 0.6, 1.4))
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


def hue(image, sigma):
    """Return channel shares, which a change of contrast leaves alone."""
    blurred = soft(image, sigma)
    # The constant keeps noise in dark areas from looking like colour.
    return blurred / (blurred.sum(axis=2, keepdims=True) + 45)


def without_specks(mask):
    _, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    areas = stats[:, cv2.CC_STAT_AREA].copy()
    areas[0] = 0
    return (areas >= max(1, SPECK * areas.max()))[labels].astype(np.uint8)


def grown(core, weak, reach):
    """Follow weaker evidence out of the core. Limbs often blend with the ground."""
    disc = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    weak = cv2.morphologyEx(weak.astype(np.uint8), cv2.MORPH_OPEN, disc) | core
    for _ in range(reach // 2):
        wider = cv2.dilate(core, disc) & weak
        if (wider == core).all():
            break
        core = wider
    return core


def restore(base_path, edited_path, target):
    """Save the composite. Return the changed share, or None if the set was drawn anew."""
    base = read_image(base_path).astype(np.float32)
    edited = read_image(edited_path).astype(np.float32)
    if base.shape != edited.shape:
        raise ValueError("An edit must keep the picture size")
    sigma = base.shape[1] / 170
    difference = np.abs(soft(edited, sigma) - soft(base, sigma)).max(axis=2)
    still = difference <= np.quantile(difference, 0.5)
    matched = tone(edited, base, still, sigma)
    difference = np.abs(soft(matched, sigma) - soft(base, sigma)).max(axis=2)
    calm = difference <= np.quantile(difference, 0.6)
    redrawn = float(np.abs(matched - base)[calm].mean()) > REDRAWN
    # An edit also sharpens and invents fine texture. Averaged over a wider area
    # that vanishes, while a new object, another hue or a new light remains.
    wide = np.abs(soft(matched, sigma * 3) - soft(base, sigma * 3)).max(axis=2)
    other = (likeness(base, matched, sigma * 2) < ALIKE) & (wide > SOLID)
    shift = np.abs(hue(matched, sigma * 2) - hue(base, sigma * 2)).max(axis=2)
    changed = (difference > CHANGED) & (other | (shift > RECOLOURED)) | (wide > RELIT)
    changed = changed.astype(np.uint8)
    changed = cv2.morphologyEx(changed, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    changed = without_specks(changed)
    changed = grown(changed, difference > FAINT, round(base.shape[1] * REACH))
    size = round(base.shape[1] / 28) | 1
    disc = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))
    changed = cv2.morphologyEx(changed, cv2.MORPH_CLOSE, disc)
    changed = cv2.dilate(changed, disc)
    share = float(changed.mean())
    # Patches of a set that was drawn anew never fit, and cut into the characters.
    if redrawn or share > WIDEST:
        write_image(target, matched.astype(np.uint8))
        return None
    alpha = soft(changed.astype(np.float32), size / 5)[..., None]
    write_image(target, (matched * alpha + base * (1 - alpha)).round().astype(np.uint8))
    return share
