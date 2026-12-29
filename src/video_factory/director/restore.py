"""Return untouched parts of an edited picture to the pixels it was edited from."""

import logging

import cv2
import numpy as np

from video_factory.images import read_image, write_image

# Raise it with every change of the result, or caches keep the old pictures.
RESTORE_VERSION = 14
CHANGED = 14
FAINT = 9
DIM = 5
SOLID = 12
RELIT = 50
UNSURE = 0.2
FOUND = 0.5
RECOLOURED = 0.05
ALIKE = 0.7
STRANGE = 0.4
TEXTURED = 30
TRUE = 0.85
SPECK = 0.04
SAME = 0.5
REACH = 0.12
WIDEST = 0.8
# Good edits keep the calmer part of the picture within 11 levels of the base.
REDRAWN = 12.5
# Filming changes fine texture such as gravel far more, although nothing moved.
FILMED = 30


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


def calmed(edited, base, still, sigma):
    """Take the sharpening of the edit back, band by band, as strong as the set shows it."""
    result = np.zeros_like(base)
    rest, wanted = edited, base
    for step in (0.25, 0.5, 1, 2, 4, 8):
        low, low_base = soft(rest, sigma * step), soft(wanted, sigma * step)
        band, source = rest - low, (wanted - low_base)[still]
        gain = source.std() / max(band[still].std(), 0.1)
        result += band * float(np.clip(gain, 0.25, 1.1))
        rest, wanted = low, low_base
    shift = wanted[still].mean(axis=0) - rest[still].mean(axis=0)
    return np.clip(result + rest + shift, 0, 255)


def relit(base_path, edited_path, target):
    """Take the light from the edit and the fine detail from the set itself."""
    base = read_image(base_path).astype(np.float32)
    edited = read_image(edited_path).astype(np.float32)
    if base.shape != edited.shape:
        raise ValueError("An edit must keep the picture size")
    sigma = base.shape[1] / 170
    # Detail of another view would leave ghosts, so such a picture stays as drawn.
    if sharpened(base, likeness(base, edited, sigma * 2), sigma * 2):
        light, day = soft(edited, sigma), soft(base, sigma)
        gain = (light.mean(axis=2) + 8) / (day.mean(axis=2) + 8)
        detail = (base - day) * np.clip(gain, 0.2, 1.6)[..., None]
        edited = np.clip(light + detail, 0, 255)
    write_image(target, edited.astype(np.uint8))


def as_before(image, figure, before, base, sigma):
    """Give the characters the sharpness they had in the frame this one was edited from."""
    known = soft(np.abs(before - base), 1.2).max(axis=2) > CHANGED
    inside = figure > 0
    # Without enough of both there is nothing to compare.
    if min(known.mean(), inside.mean()) < 0.001:
        return image
    result = np.zeros_like(image)
    rest, wanted = image, before
    for step in (0.25, 0.5, 1):
        low, low_before = soft(rest, sigma * step), soft(wanted, sigma * step)
        # Medians look at the fur, not at a few hard outlines.
        now = np.median(np.abs(rest - low)[inside])
        then = np.median(np.abs(wanted - low_before)[known])
        result += (rest - low) * float(np.clip(then / max(now, 0.1), 0.25, 1))
        rest, wanted = low, low_before
    return np.clip(result + rest, 0, 255)


def shaded(base, edited, figure, sigma):
    """Keep the set around the figure. Take over only the shadow that falls on it."""
    free = 1 - cv2.dilate(figure, np.ones((3, 3), np.uint8)).astype(np.float32)
    weight = soft(free, sigma * 1.5) + 1e-3
    light, wanted = (
        soft(x.mean(axis=2) * free, sigma * 1.5) / weight for x in (edited, base)
    )
    shade = np.clip((light + 4) / (wanted + 4), 0.35, 1)
    return base * shade[..., None]


def likeness(first, second, sigma):
    """Correlate local structure. More contrast or sharpness keeps the value high."""
    a, b = (soft(x, 1.2).mean(axis=2) for x in (first, second))
    mean_a, mean_b = soft(a, sigma), soft(b, sigma)
    spread_a = np.maximum(soft(a * a, sigma) - mean_a**2, 4)
    spread_b = np.maximum(soft(b * b, sigma) - mean_b**2, 4)
    return (soft(a * b, sigma) - mean_a * mean_b) / np.sqrt(spread_a * spread_b)


def sharpened(base, alike, sigma):
    """Tell a set with bolder texture from one drawn anew by its unchanged structure."""
    grey = base.mean(axis=2)
    textured = soft(grey * grey, sigma) - soft(grey, sigma) ** 2 > TEXTURED
    return textured.any() and float(np.median(alike[textured])) > TRUE


def hue(image, sigma):
    """Return channel shares, which a change of contrast leaves alone."""
    blurred = soft(image, sigma)
    # The constant keeps noise in dark areas from looking like colour.
    return blurred / (blurred.sum(axis=2, keepdims=True) + 45)


def without_specks(mask, alike, wide):
    """Drop crumbs, and areas where the edit only made the same texture stronger."""
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    areas = stats[:, cv2.CC_STAT_AREA].copy()
    areas[0] = 0
    keep = areas >= max(1, SPECK * areas.max())
    total = np.maximum(np.bincount(labels.ravel(), minlength=count), 1)
    same = np.bincount(labels.ravel(), alike.ravel(), count) / total > SAME
    lit = np.bincount(labels.ravel(), wide.ravel(), count) / total > RELIT
    return (keep & (lit | ~same))[labels].astype(np.uint8)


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


def coverage(figure):
    share = float((figure > 0.5).mean())
    if share < 0.001 or share > WIDEST:
        return f"Segmentation covers {share:.2%}, using colour differences"


def silhouette(figure, base, matched, sigma):
    """Turn confidence into a solid shape, without things the set already had."""
    # Held objects and covered heads score lower than the body they belong to.
    count, labels = cv2.connectedComponents((figure > UNSURE).astype(np.uint8))
    alike = likeness(base, matched, sigma * 2)
    core = np.zeros(figure.shape, np.uint8)
    for i in range(1, count):
        part = labels == i
        if figure[part].max() > 0.5 and float(np.median(alike[part])) < ALIKE:
            core[part] = 1
    disc = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (round(sigma) | 1,) * 2)
    return cv2.morphologyEx(core, cv2.MORPH_CLOSE, disc)


def segmented(base, matched, quiet, figure, sigma, target, before=None):
    core = silhouette(figure, base, matched, sigma)
    # Measure the surroundings without bleeding the figure into the wall.
    free = (1 - core).astype(np.float32)
    delta = matched - base
    local = soft(delta * free[..., None], sigma * 0.6)
    local /= (soft(free, sigma * 0.6) + 1e-3)[..., None]
    # A change in just one channel is often a tint on the same wallpaper.
    strong = ((local**2).mean(axis=2) > RELIT**2) & (np.abs(delta).max(axis=2) > RELIT)
    strong &= core == 0
    _, labels, stats, _ = cv2.connectedComponentsWithStats(strong.astype(np.uint8))
    # A small object must touch the silhouette. An isolated new piece of
    # furniture needs a substantial footprint away from it.
    distance = cv2.distanceTransform(1 - core, cv2.DIST_L2, 5)
    keep = stats[:, cv2.CC_STAT_AREA] >= core.size * 0.005
    keep[np.unique(labels[distance < 3 * sigma])] = False
    keep[np.unique(labels[distance <= 1.5])] = True
    # A bag on a thin strap hangs beside the figure. Repainted walls differ less.
    sizes = np.maximum(stats[:, cv2.CC_STAT_AREA], 1)
    power = np.bincount(labels.ravel(), np.abs(delta).mean(axis=2).ravel()) / sizes
    keep |= (sizes >= core.size * 0.0005) & (power > 2 * RELIT)
    keep[0] = False
    extra = keep[labels]
    solid = core | extra.astype(np.uint8)
    # Confidence is not opacity: only the very edge of the shape is soft.
    inner = soft(solid.astype(np.float32), 1.2)[..., None]
    distance = cv2.distanceTransform(1 - solid, cv2.DIST_L2, 5)
    fade = np.clip(1 - distance / (sigma * 12), 0, 1)[..., None]
    ground = base + fade * (shaded(base, quiet, solid, sigma) - base)
    if before is not None:
        matched = as_before(matched, solid, before, base, sigma)
    result = matched * inner + ground * (1 - inner)
    write_image(target, result.round().astype(np.uint8))
    return float(solid.mean())


def restore(
    base_path,
    edited_path,
    target,
    figure=None,
    *,
    before=None,
    redrawn_above=REDRAWN,
):
    """Save the composite. Return the changed share, or None if the set was drawn anew."""
    base = read_image(base_path).astype(np.float32)
    edited = read_image(edited_path).astype(np.float32)
    if base.shape != edited.shape:
        raise ValueError("An edit must keep the picture size")
    sigma = base.shape[1] / 170
    difference = np.abs(soft(edited, sigma) - soft(base, sigma)).max(axis=2)
    still = difference <= np.quantile(difference, 0.5)
    matched = tone(edited, base, still, sigma)
    if figure is not None:
        if figure.shape != base.shape[:2]:
            raise ValueError("A mask must match the picture size")
        figure = figure.astype(np.float32)
        if figure.max() > 1:
            figure /= 255
        if reason := coverage(figure):
            logging.warning(reason)
            figure = None
    difference = np.abs(soft(matched, sigma) - soft(base, sigma)).max(axis=2)
    calm = difference <= np.quantile(difference, 0.6)
    # An edit also sharpens and invents fine texture. Averaged over a wider area
    # that vanishes, while a new object, another hue or a new light remains.
    wide = np.abs(soft(matched, sigma * 3) - soft(base, sigma * 3)).max(axis=2)
    alike = likeness(base, matched, sigma * 2)
    redrawn = float(np.abs(matched - base)[calm].mean()) > redrawn_above
    redrawn = redrawn and not sharpened(base, alike, sigma * 2)
    other = (alike < ALIKE) & (wide > SOLID)
    shift = np.abs(hue(matched, sigma * 2) - hue(base, sigma * 2)).max(axis=2)
    changed = (difference > CHANGED) & (other | (shift > RECOLOURED)) | (wide > RELIT)
    changed = changed.astype(np.uint8)
    changed = cv2.morphologyEx(changed, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    changed = without_specks(changed, alike, wide)
    quiet = calmed(edited, base, still, sigma)
    if figure is not None:
        # A character the model failed to find must not be wiped off the picture.
        found = float(((figure > UNSURE) & (changed > 0)).sum()) / max(changed.sum(), 1)
        if found >= FOUND or not changed.any():
            if before is not None:
                before = read_image(before).astype(np.float32)
            return segmented(base, matched, quiet, figure, sigma, target, before)
        logging.warning(f"Segmentation finds {found:.0%} of the change, ignored")
    left = np.abs(soft(quiet, sigma) - soft(base, sigma)).max(axis=2)
    weak = (difference > FAINT) & (left > FAINT)
    # Dark legs on a dark floor hardly differ in level, but the structure is new.
    weak |= (difference > DIM) & (alike < STRANGE)
    reach = round(base.shape[1] * REACH)
    # Judge the growth on the calmed picture, or stripes made bolder join the figure.
    differs = (likeness(base, quiet, sigma * 2) < 0.8) | (alike < STRANGE)
    tinted = np.abs(hue(quiet, sigma * 2) - hue(base, sigma * 2)).max(axis=2)
    figure = grown(changed, weak & (differs | (tinted > RECOLOURED * 0.7)), reach)
    changed = grown(changed, weak, reach)
    size = round(base.shape[1] / 28) | 1
    disc = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))
    changed = cv2.morphologyEx(changed, cv2.MORPH_CLOSE, disc)
    changed = cv2.dilate(changed, disc)
    share = float(changed.mean())
    # Patches of a set that was drawn anew never fit, and cut into the characters.
    if redrawn or share > WIDEST:
        write_image(target, matched.astype(np.uint8))
        return None
    # The figure keeps its contrast. The rim around it is set, as calm as the base.
    small = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (round(sigma * 4) | 1,) * 2)
    figure = cv2.morphologyEx(figure, cv2.MORPH_CLOSE, small)
    figure = cv2.dilate(figure, np.ones((3, 3), np.uint8))
    inner = soft(figure.astype(np.float32), sigma * 0.6)[..., None]
    alpha = soft(changed.astype(np.float32), size / 5)[..., None]
    result = matched * inner + shaded(base, quiet, figure, sigma) * (1 - inner)
    write_image(target, (result * alpha + base * (1 - alpha)).round().astype(np.uint8))
    return share
