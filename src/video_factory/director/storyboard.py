"""Draw keyframes, verify them with the vision model and keep the best take."""

import uuid

import cv2
from PIL import Image, ImageOps

from video_factory.images import read_image
from video_factory.postprocessing import fingerprint
from video_factory.qa import segment, semantic
from video_factory.storage import digest, read, write

from .overlays import composite
from .restore import RESTORE_VERSION, coverage, relit, restore
from .sheet import sheet

STEP = 7919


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


IDENTITY = (
    "Image 1 is a portrait. Compare it with the closest matching character in "
    "image 2, ignoring other characters, background, pose and lighting. "
    "Is there a clear mismatch in species, clothing, main colours or a distinctive "
    "part visibly missing? Do not count cropped or hidden details as missing."
)


def grade(path, checks, config, identities=None):
    """Return checked answers, or the reason why nothing could be checked."""
    if not checks and not identities:
        return [], None
    if not config.get("vision_model"):
        return [], "vision_model is not configured"
    options = {"model": config["vision_model"]}
    if "vision_endpoint" in config:
        options["endpoint"] = config["vision_endpoint"]
    try:
        answers = semantic.verify([path], checks, **options) if checks else []
        for actor, ref in (identities or {}).items():
            prompt = IDENTITY
            if ref.get("match"):
                prompt += " Apply these reference instructions: " + ref["match"]
            question = {"ask": prompt, "is": False, "weight": "must"}
            (answer,) = semantic.verify([ref["picture"], path], [question], **options)
            answers.append(dict(answer, character=actor))
        return answers, None
    except Exception as exc:
        return [], f"{type(exc).__name__}: {exc}"


def failures(answers):
    lost = [a for a in answers if not a["passed"]]
    must = sum(a["weight"] == "must" for a in lost)
    return must, len(lost) - must


def draw(provider, order, size, seed, takes, folder, config):
    identities = order.get("identities", {}) if config.get("check_identity") else {}
    policy = [order["check"], config.get("vision_model")]
    if identities:
        policy.extend(
            [
                IDENTITY,
                config.get("vision_endpoint"),
                identities,
                [digest(ref["picture"]) for ref in identities.values()],
            ]
        )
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
        details = {}
        if order.get("relight"):
            edited, path = path, dest / f"relit-{RESTORE_VERSION}.png"
            if not path.exists():
                relit(order["refs"][0], edited, path)
        elif order["base"] and not order.get("whole"):
            # Repeated edits sharpen the whole picture. Keep the set itself exact.
            figure = None
            suffix = ""
            # Behind an edited frame its own characters are still standing. With a
            # mask the new ones go straight onto the empty set.
            background = order.get("background", order["refs"][0])
            if config.get("segment_model") and order.get("phrases"):
                mask, key = segment.mask(dest, path, order["phrases"], config)
                figure = read_image(mask, cv2.IMREAD_GRAYSCALE)
                if figure is None:
                    raise ValueError(f"Cannot read mask {mask}")
                details["mask"] = str(mask)
                if reason := coverage(figure / 255):
                    details["fallback"] = reason
                suffix = "-" + key
                if background != order["refs"][0]:
                    suffix += "-" + digest(background)[:8]
            edited, path = path, dest / f"restored-{RESTORE_VERSION}{suffix}.png"
            if not path.exists():
                if figure is None:
                    restore(order["refs"][0], edited, path)
                else:
                    source = order["refs"][0]
                    before = source if source != background else None
                    restore(background, edited, path, figure, before=before)
        key = fingerprint([digest(path), *policy])
        receipt = dest / f"check-{key[:16]}.json"
        if receipt.exists():
            answers = read(receipt)
        else:
            answers, unavailable = grade(path, order["check"], config, identities)
            if unavailable is None:
                write(receipt, answers)
        row = dict(
            path=str(path),
            take=take,
            answers=answers,
            failed=failures(answers),
            **details,
        )
        if best is None or (not unavailable and row["failed"] < best["failed"]):
            best = row
        if unavailable or not any(row["failed"]):
            break
    return dict(best, unavailable=unavailable)


def storyboard(provider, orders, size, seed, takes, root, target, config):
    """Render keyframes in order. An edited frame waits for the frame it edits."""
    frames = {}
    empty = {}
    sets = {}
    rows = []
    for name, order in orders.items():
        if "picture" in order or "crop" in order:
            identities = (
                order.get("identities") if config.get("check_identity") else None
            )
            source = order.get("picture") or frames[order["base"]]
            path = fit(source, size, root / "supplied", order.get("crop"))
            answers, unavailable = grade(path, order["check"], config, identities)
            row = dict(
                path=str(path),
                take=0,
                answers=answers,
                failed=failures(answers),
                unavailable=unavailable,
            )
        else:
            base = [frames[order["base"]]] if order["base"] else []
            if base and not order.get("whole"):
                sets[name] = sets.get(order["base"], base[0])
                order = dict(order, background=str(sets[name]))
            row = draw(
                provider,
                dict(order, refs=[str(p) for p in [*base, *order["refs"]]]),
                size,
                seed,
                takes,
                root,
                config,
            )
        if "crop" in order and order.get("base") in empty:
            parent = empty[order["base"]]
            row["empty"] = str(fit(parent, size, root / "supplied", order["crop"]))
        if layers := order.get("overlays"):
            row.setdefault("empty", row["path"])
            row["path"] = str(
                composite(row["path"], layers, root / "overlays", row["empty"])
            )
        if "empty" in row:
            empty[name] = row["empty"]
        frames[name] = row["path"]
        checked = bool(row["answers"]) and not row["unavailable"]
        if "identities" in order:
            row["identities"] = order["identities"]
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
