"""Place artwork on a finished set before it becomes a reference."""

import uuid
from math import ceil
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from video_factory.postprocessing import fingerprint

VERSION = 1


def font_path(item):
    if "font" in item:
        return Path(item["font"])
    for name in ("arialbd.ttf", "DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf"):
        try:
            return Path(ImageFont.truetype(name, 16).path)
        except OSError:
            continue
    raise ValueError("supply a font with Cyrillic letters")


def validate(item):
    """Require clockwise corners and a usable area on the normalized canvas."""
    points = np.array(item["at"], np.float32)
    if not cv2.isContourConvex(points):
        raise ValueError("crossed or non-convex corners")
    area = cv2.contourArea(points, oriented=True)
    if area < 0:
        raise ValueError("corners must run clockwise from top left")
    if area <= 0.0001:
        raise ValueError("quadrilateral is too small")
    if "text" in item:
        try:
            ImageFont.truetype(str(font_path(item)), 16)
        except OSError as exc:
            raise ValueError("cannot read font") from exc


def artwork(item):
    if "picture" in item:
        with Image.open(item["picture"]) as source:
            image = source.convert("RGBA")
        if item.get("cut_white"):
            pixels = np.array(image)
            white = pixels[:, :, :3].min(axis=2) >= 245
            # A white rim joins every border component to the same flood.
            mask = np.pad(white.astype(np.uint8), 1, constant_values=1)
            cv2.floodFill(mask, None, (0, 0), 2)
            pixels[mask[1:-1, 1:-1] == 2, 3] = 0
            image = Image.fromarray(pixels)
        return image

    text = item["text"]
    face = ImageFont.truetype(str(font_path(item)), 128)
    options = dict(font=face, align="center", spacing=18)
    draw = ImageDraw.Draw(Image.new("L", (1, 1)))
    x, y, right, bottom = draw.multiline_textbbox((0, 0), text, **options)
    image = Image.new("RGBA", (ceil(right - x), ceil(bottom - y)))
    ImageDraw.Draw(image).multiline_text(
        (-x, -y), text, fill=item.get("colour", "#202020"), **options
    )
    return image


def project(image, corners, size):
    """Filter premultiplied colours so transparent edges leave no fringe."""
    edges = np.linalg.norm(corners - np.roll(corners, -1, axis=0), axis=1)
    w, h = (max(2, round(2 * max(edges[i::2]))) for i in (0, 1))
    source = image.convert("RGBa").resize((w, h), Image.Resampling.LANCZOS)
    rect = np.float32([[0, 0], [w, 0], [w, h], [0, h]]) - 0.5
    matrix = cv2.getPerspectiveTransform(rect, corners * 2 - 0.5)
    large = cv2.warpPerspective(np.asarray(source), matrix, tuple(2 * s for s in size))
    return cv2.resize(large, size, interpolation=cv2.INTER_AREA).astype(np.float32)


def distress(shape, wear):
    """Combine small chips with larger patches of missing paint."""
    rng = np.random.default_rng(42)
    grain = rng.standard_normal(shape, dtype=np.float32)
    patches = cv2.GaussianBlur(grain, (0, 0), 1.5)
    chips = (grain + 5 * patches) * 0.5 - 3 * (1 - wear)
    return 1 - np.clip(chips * 2 * wear, 0, 1)


def apply(canvas, wall, light, item):
    height, width = wall.shape[:2]
    corners = np.float32(item["at"]) * np.float32([width, height])
    ink = project(artwork(item), corners, (width, height))
    paint = item.get("surface", "paint" if "text" in item else "object") == "paint"
    if not paint:
        detail = np.abs(wall - cv2.GaussianBlur(wall, (0, 0), 1)).mean()
        ink = cv2.GaussianBlur(
            ink, (0, 0), float(np.clip(0.8 - detail / 18, 0.45, 0.8))
        )
    ink *= item.get("opacity", 1)
    if wear := item.get("wear", 0.5 if paint else 0):
        ink *= distress((height, width), wear)[..., None]
    alpha = ink[..., 3:] / 255
    colour = ink[..., :3] * light
    if paint:
        texture = wall - cv2.GaussianBlur(wall, (0, 0), 3)
        colour += texture * alpha * 0.8
    else:
        shadow = cv2.GaussianBlur(alpha, (0, 0), 1.6)
        canvas[2:, 1:] *= 1 - 0.22 * shadow[:-2, :-1, None]
    canvas *= 1 - alpha
    canvas += colour


def composite(source, layers, folder, empty=None):
    """Cache a separate set, including image and font contents in its key."""
    items = [
        dict(item, picture=Path(item["picture"]))
        if "picture" in item
        else dict(item, font=font_path(item))
        for item in layers
    ]
    backdrop = Path(empty or source)
    key = fingerprint([VERSION, Path(source), backdrop, items])
    target = folder / (key + ".png")
    if target.exists():
        return target

    with Image.open(backdrop) as image:
        wall = np.asarray(image.convert("RGB"), np.float32)
    # Sample illumination from the original wall, even where layers overlap.
    ambient = cv2.GaussianBlur(wall, (0, 0), max(2, min(wall.shape[:2]) / 40))
    grey = ambient.mean(axis=2, keepdims=True)
    light = np.minimum(1.12, ((0.7 * grey + 0.3 * ambient + 5) / 185) ** 0.8)
    if backdrop == Path(source):
        canvas = wall.copy()
    else:
        with Image.open(source) as image:
            canvas = np.array(image.convert("RGB"), np.float32)
    for item in items:
        apply(canvas, wall, light, item)

    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / (uuid.uuid4().hex + ".png")
    Image.fromarray(canvas.clip(0, 255).round().astype(np.uint8)).save(tmp)
    tmp.replace(target)
    return target
