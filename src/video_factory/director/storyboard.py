"""Draw keyframes, verify them with the vision model and keep the best take."""

import uuid

from PIL import Image, ImageOps

from video_factory.postprocessing import fingerprint
from video_factory.qa import semantic
from video_factory.storage import digest, read, write

from .restore import restore
from .sheet import sheet

STEP = 7919
RESTORE_VERSION = 6


def fit(source, size, folder, crop=None):
    """Crop a supplied picture to the canvas without distortion."""
    key = ["fit", digest(source), size, *([crop] if crop else [])]
    target = folder / (fingerprint(key) + ".png")
    if not target.exists():
        folder.mkdir(parents=True, exist_ok=True)
        tmp = folder / (uuid.uuid4().hex + ".png")
        with Image.open(source) as image:
            image = image.convert("RGB")
            if crop:
                # Fractions refer to the picture as the whole canvas shows it.
                scale = min(image.width / size[0], image.height / size[1])
                full = [round(side * scale) for side in size]
                image = ImageOps.fit(image, full, Image.Resampling.LANCZOS)
                x, y, part = crop["left"], crop["top"], crop["width"]
                box = (x, y, x + part, y + part)
                image = image.crop([round(v * s) for v, s in zip(box, full * 2)])
            ImageOps.fit(image, size, Image.Resampling.LANCZOS).save(tmp)
        tmp.replace(target)
    return target


def grade(path, checks, config):
    """Return checked answers, or the reason why nothing could be checked."""
    if not checks:
        return [], None
    if "vision_model" not in config:
        return [], "vision_model is not configured"
    options = {"model": config["vision_model"]}
    if "vision_endpoint" in config:
        options["endpoint"] = config["vision_endpoint"]
    try:
        return semantic.verify([path], checks, **options), None
    except Exception as exc:
        return [], f"{type(exc).__name__}: {exc}"


def failures(answers):
    lost = [a for a in answers if not a["passed"]]
    must = sum(a["weight"] == "must" for a in lost)
    return must, len(lost) - must


def draw(provider, order, size, seed, takes, folder, config):
    work = folder / fingerprint(
        [order["prompt"], [digest(p) for p in order["refs"]], size, seed]
    )
    best = None
    unavailable = None
    for take in range(takes):
        dest = work / f"take-{take}"
        dest.mkdir(parents=True, exist_ok=True)
        request = dict(
            resolution=f"{size[0]}x{size[1]}",
            video_prompt_type="I" if order["refs"] else "",
            repeat_generation=1,
            seed=seed + STEP * take,
            image_refs=order["refs"],
            prompt=order["prompt"],
        )
        path = provider.submit("image", request, dest, None)
        if order["base"] and not order.get("whole"):
            # Repeated edits sharpen the whole picture. Keep the set itself exact.
            edited, path = path, dest / f"restored-{RESTORE_VERSION}.png"
            if not path.exists():
                restore(order["refs"][0], edited, path)
        key = fingerprint([digest(path), order["check"], config.get("vision_model")])
        receipt = dest / f"check-{key[:16]}.json"
        if receipt.exists():
            answers = read(receipt)
        else:
            answers, unavailable = grade(path, order["check"], config)
            if unavailable is None:
                write(receipt, answers)
        row = dict(path=str(path), take=take, answers=answers, failed=failures(answers))
        if best is None or row["failed"] < best["failed"]:
            best = row
        if unavailable or not any(row["failed"]):
            break
    return dict(best, unavailable=unavailable)


def storyboard(provider, orders, size, seed, takes, root, target, config):
    """Render keyframes in order. An edited frame waits for the frame it edits."""
    frames = {}
    rows = []
    for name, order in orders.items():
        if "picture" in order or "crop" in order:
            source = order.get("picture") or frames[order["base"]]
            path = fit(source, size, root / "supplied", order.get("crop"))
            answers, unavailable = grade(path, order["check"], config)
            row = dict(
                path=str(path),
                take=0,
                answers=answers,
                failed=failures(answers),
                unavailable=unavailable,
            )
        else:
            base = [frames[order["base"]]] if order["base"] else []
            row = draw(
                provider,
                dict(order, refs=[str(p) for p in [*base, *order["refs"]]]),
                size,
                seed,
                takes,
                root,
                config,
            )
        frames[name] = row["path"]
        checked = bool(row["answers"])
        rows.append(
            dict(
                row,
                id=name,
                label=f"{name} #{row['take']}",
                ok=not row["failed"][0] if checked else None,
            )
        )
        write(target / "storyboard.json", rows)
        sheet(rows, target / "storyboard.jpg", config.get("font"))
    return frames, rows
