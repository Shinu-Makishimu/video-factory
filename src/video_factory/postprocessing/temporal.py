"""Conservative preview compositor. Only the final edit clock is writable."""

import re
import time
import uuid
from pathlib import Path

import cv2
import numpy as np

from video_factory.images import read_image, write_image
from video_factory.planner.temporal import build
from video_factory.postprocessing import fingerprint, media
from video_factory.postprocessing.regions import encode
from video_factory.providers.vision import frames
from video_factory.qa.visual import corners
from video_factory.storage import digest, environment, read, write


def grey(image):
    return cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)


def motion(x, y):
    """Round-trip check on a bounded grid. Separate dominant and residual motion."""
    h, w = x.shape[:2]
    scale = min(1, 320 / w)
    size = (round(w * scale), round(h * scale))
    a, b = [cv2.resize(grey(i), size, interpolation=cv2.INTER_AREA) for i in (x, y)]

    def flow(u, v):
        return cv2.calcOpticalFlowFarneback(u, v, None, 0.5, 3, 17, 3, 5, 1.2, 0)

    f = flow(a, b)
    r = flow(b, a)
    grid = np.indices(a.shape, dtype="f")[::-1].transpose(1, 2, 0).copy()
    error = np.linalg.norm(
        f
        + cv2.remap(
            r,
            grid + f,
            None,
            cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_CONSTANT,
            borderValue=100,
        ),
        axis=2,
    )
    good = error < 0.9
    if good.mean() < 0.5:
        raise ValueError("Insufficient bidirectional flow")
    camera = np.median(f[good], axis=0)
    stats = dict(
        camera=(camera / scale).tolist(),
        residual=float(np.linalg.norm(f[good] - camera, axis=1).mean() / scale),
        confidence=float(good.mean()),
    )
    return (
        stats,
        cv2.resize(f, (w, h)) / scale,
        cv2.resize(good.astype("uint8"), (w, h), interpolation=cv2.INTER_NEAREST),
    )


def fit_plate(anchor, asset):
    plate = read_image(asset)
    if plate is None:
        raise ValueError("Missing clean plate")
    h, w = anchor.shape[:2]
    plate = cv2.resize(plate, (w, h), interpolation=cv2.INTER_AREA)
    shift, response = cv2.phaseCorrelate(
        grey(plate).astype("f"), grey(anchor).astype("f")
    )
    if (
        not np.isfinite([*shift, response]).all()
        or response < 0.13
        or max(map(abs, shift)) > 1
    ):
        raise ValueError("Unregistered background or uncovered borders")
    # Estimate a low frequency exposure field only from matching background pixels.
    diff = anchor.astype("f") - plate
    bias = np.median(corners(anchor) - corners(plate), axis=0)
    valid = (abs(diff - bias).max(2) < 24).astype("f")
    if valid.mean() < 0.38:
        raise ValueError("Insufficient clean background")
    kernel = max(5, round(w * 0.06) | 1)
    weight = cv2.blur(valid, (kernel, kernel))[:, :, None]
    field = cv2.blur(diff * valid[:, :, None], (kernel, kernel))
    balanced = plate + (field + 0.1 * bias) / (weight + 0.1)
    # Keep original fine texture where agreement is strong.
    alpha = cv2.blur(valid, (5, 5))[:, :, None] * valid[:, :, None]
    return np.rint(balanced * (1 - alpha) + anchor * alpha).clip(0, 255).astype("uint8")


def composite(image, plate):
    """Estimate a smooth screen from both margins. Retain contact shadows."""
    h, w = image.shape[:2]
    margin = max(2, w // 14)
    sides = np.stack(
        [np.median(edge, axis=1) for edge in (image[:, :margin], image[:, -margin:])],
        axis=1,
    ).astype("f")
    sides = cv2.blur(sides, (1, max(3, h // 40)))
    screen = sides[:, 0:1] + np.linspace(0, 1, w, dtype="f")[None, :, None] * (
        sides[:, 1:] - sides[:, 0:1]
    )
    diff = image.astype("f") - screen
    luma = diff.mean(2)
    chroma = abs(diff - luma[:, :, None]).max(2)
    # Near-neutral darkening is more likely a cast shadow than a solid body.
    coverage = np.maximum(chroma / 11, abs(luma) / 47)
    fg = (coverage > 1).astype("uint8")
    fg = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    contours, _ = cv2.findContours(fg, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    for c in contours:
        if cv2.contourArea(c) < w * h * 0.0005:
            cv2.drawContours(fg, [c], 0, 1, -1)
    if not 0.015 < fg.mean() < 0.75:
        raise ValueError("No credible screen separation")
    alpha = np.maximum(
        cv2.GaussianBlur(fg.astype("f"), (5, 5), 0.85),
        np.clip((coverage - 0.5) * 2, 0, 1),
    )
    shadow = np.clip((luma + 7) / np.maximum(screen.mean(2), 1), -0.45, 0)
    # Carry the source screen's fine lighting, grain and shadow texture.
    residual = luma - cv2.GaussianBlur(luma, (0, 0), max(2, w / 90))
    detail = np.clip(residual, -4, 4) * np.clip(1 - coverage, 0, 1)
    bg = plate * (1 + shadow[:, :, None]) + detail[:, :, None]
    mask = np.rint(255 * (1 - alpha)).astype("uint8")
    # Remove neutral screen spill from the feather band only.
    rim = cv2.morphologyEx(fg, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8))
    soft = (rim > 0) & (chroma < 19) & (abs(luma) < 48)
    mask[soft] = np.maximum(
        mask[soft], np.clip(255 - 10 * chroma[soft], 0, 255).astype("uint8")
    )
    return blend_mask(image, bg, mask), mask


def blend_mask(image, edit, mask):
    return (
        np.rint(
            image + (edit.astype("f") - image) * (mask[:, :, None].astype("f") / 255)
        )
        .clip(0, 255)
        .astype("uint8")
    )


def bridge(prev, current, next_image, t, method):
    stats, flow, valid = motion(prev, next_image)
    h, w = prev.shape[:2]
    grid = np.indices((h, w), dtype="f")[::-1].transpose(1, 2, 0)

    def warp(image, factor):
        return cv2.remap(
            image,
            grid + flow * factor,
            None,
            cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_REPLICATE,
        ).astype("f")

    left, right = warp(prev, -t), warp(next_image, 1 - t)
    error = abs(left - right).mean(2)
    if error.mean() > 10 or valid.mean() < 0.9:
        raise ValueError("Unreliable interpolation across occlusion or cut")
    target = left * (1 - t) + right * t
    if method == "jolt":
        shift, response = cv2.phaseCorrelate(grey(current).astype("f"), grey(target))
        if response < 0.45 or not 1 < np.linalg.norm(shift) < min(w, h) * 0.025:
            raise ValueError("Unreliable registration or excessive crop")
        transform = np.float32([[1, 0, shift[0]], [0, 1, shift[1]]])
        valid_border = cv2.warpAffine(np.ones((h, w), "f"), transform, (w, h))
        aligned = cv2.warpAffine(current, transform, (w, h)).astype("f")
        if (
            np.max(error[valid_border < 1], initial=0) > 24
            or abs(aligned - target)[valid_border == 1].mean() > 7
        ):
            raise ValueError("Missing border or parallax")
        target = aligned + (1 - valid_border[:, :, None]) * target
    elif method == "colour":
        reliable = (error < 12) & (valid > 0)
        shift = np.median((target - current)[reliable], axis=0)
        if not 6 <= max(abs(shift)) <= 55 or abs(target - current - shift).mean() > 9:
            raise ValueError("Unverified colour pulse")
        target = current + shift
    elif (error > 25).mean() > 0.01:
        raise ValueError("Local inpainting unavailable for disocclusion")
    mask = np.full((h, w), 255, "uint8")
    return blend_mask(current, target, mask), mask, stats


def render_edits(src, items, folder, deadline):
    masks = folder / "masks"
    masks.mkdir()
    estimates = []
    for row in items:
        a, b = row["output"]
        method = row["method"]
        if method == "plate":
            anchor = next(frames(src, row["anchor"], row["anchor"] + 1, 1))[1]
            plate = fit_plate(anchor, row["reference"])
            for label, still in [("plate", plate), ("anchor", anchor)]:
                if not write_image(folder / f"{label}-{a}.png", still):
                    raise OSError("Cannot save plate evidence")
            previous = None
            # Keep the preceding frame for a streaming motion check.
            for i, image in frames(src, a, b, 1):
                if time.monotonic() > deadline:
                    raise TimeoutError("Repair budget exhausted")
                edited, mask = composite(image, plate)
                stats = {}
                if previous is not None:
                    stats, _, good = motion(image, previous)
                    if np.linalg.norm(stats["camera"]) > 2.5:
                        raise ValueError("Camera motion exceeds plate registration")
                    if not write_image(str(masks / f"{i}-reliable.png"), good * 255):
                        raise OSError("Cannot save flow")
                previous = image
                stats.update(
                    before=float(abs(corners(image) - corners(plate)).mean()),
                    after=float(abs(corners(edited) - corners(plate)).mean()),
                )
                if stats["after"] >= stats["before"] * 0.65:
                    raise ValueError("Background mismatch persists")
                save(masks, i, edited, mask)
                estimates.append(dict(frame=i, **stats))
        else:
            images = dict(frames(src, a - 1, b + 1, 1))
            for i in range(a, b):
                edited, mask, stats = bridge(
                    images[a - 1],
                    images[i],
                    images[b],
                    (i - a + 1) / (b - a + 1),
                    method,
                )
                save(masks, i, edited, mask)
                estimates.append(dict(frame=i, **stats))
    write(folder / "motion.json", estimates)


def save(folder, i, image, mask):
    for name, data in [(f"{i}.png", mask), (f"{i}-edit.png", image)]:
        if not write_image(str(folder / name), data):
            raise OSError("Cannot save edit")


def assemble_preview(plan, items, folder, deadline):
    src = Path(plan["source"])
    count = plan["before"]["frames"]
    allowed = {i for row in items for i in range(*row["output"])}

    def images():
        for i, image in frames(src, 0, count, 1):
            if time.monotonic() > deadline:
                raise TimeoutError("Repair budget exhausted")
            yield (
                read_image(str(folder / "masks" / f"{i}-edit.png"))
                if i in allowed
                else image
            )

    return encode(folder / "master.mp4", src, images(), count)


def comparisons(folder, plan, items):
    rate = plan["before"]["fps"]
    src = Path(plan["source"])
    for j, row in enumerate(items):
        a, b = row["context"]
        length = (b - a) / rate
        args = []
        for video in (src, folder / "master.mp4"):
            args.extend(["-ss", a / rate, "-t", length, "-i", video])
        media.ff(
            folder / f"comparison-{j}.mp4",
            *args,
            "-filter_complex",
            "[0:v][1:v]hstack=inputs=2[v]",
            "-map",
            "[v]",
            "-map",
            "0:a?",
            "-c:a",
            "aac",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-crf",
            15,
        )


def attempt(folder, plan, items, deadline):
    from video_factory.qa.temporal import verify

    src = Path(plan["source"])
    write(folder / "phase.json", {"phase": "composite"})
    render_edits(src, items, folder, deadline)
    write(folder / "phase.json", {"phase": "assembly"})
    master = assemble_preview(plan, items, folder, deadline)
    comparisons(folder, plan, items)
    write(folder / "phase.json", {"phase": "verify master"})
    verify(folder, plan, items, master)
    if time.monotonic() > deadline:
        raise TimeoutError("Repair budget exhausted")
    write(folder / "phase.json", {"phase": "delivery"})
    delivery = media.ff(
        folder / "preview.mp4",
        "-i",
        master,
        "-map",
        "0:v:0",
        "-map",
        "0:a?",
        "-c:a",
        "copy",
        "-c:v",
        "libx264",
        "-crf",
        8,
        "-preset",
        "veryfast",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
    )
    verify(folder, plan, items, delivery, True)
    return delivery


def repair(run_id, policy="report", budget=1800, limit=8):
    from video_factory.generation import exclusive

    if (
        not re.fullmatch("[a-f0-9]{32}", run_id)
        or policy not in ("report", "preview")
        or budget <= 0
        or limit < 1
    ):
        raise ValueError("Invalid repair request")
    base = environment()["runs"] / run_id
    if not (base / "plan.json").is_file():
        raise ValueError("Missing run")
    with exclusive(base / "temporal" / "repair.lock"):
        plan = build(base)
        return process(base, plan, policy, budget, limit)


def process(base, plan, policy, budget, limit):
    version = fingerprint(
        [
            Path(__file__).with_name("regions.py"),
            Path(__file__),
            Path(__file__).parents[1] / "planner" / "temporal.py",
            Path(__file__).parents[1] / "qa" / "temporal.py",
            cv2.__version__,
            np.__version__,
        ]
    )
    key = fingerprint([plan, version, policy, limit, budget])
    root = base / "temporal" / "7.4" / key[:16]
    result = root / "result.json"
    if result.exists():
        saved = read(result)
        if saved["key"] == key and all(
            Path(p).is_file() and digest(p) == h for p, h in saved["artifacts"].items()
        ):
            return dict(saved, cached=True)
    folder = root / uuid.uuid4().hex[:10]
    folder.mkdir(parents=True)
    write(folder / "plan.json", plan)
    write(folder / "before.json", plan["before"])
    rows = plan["decisions"]
    planned = [r for r in rows if r.get("method")]
    items = planned[:limit] if policy == "preview" else []
    start = time.monotonic()
    summary = dict(
        key=key,
        policy=policy,
        folder=str(folder),
        baseline=plan["source"],
        selected=plan["source"],
        attempted=len(items),
        accepted=0,
        rejected=0,
        skipped=sum(r["status"] == "skipped" for r in rows),
        planned=len(planned),
        unresolved=sum(r["status"] != "skipped" for r in rows),
        artifacts={},
        cached=False,
    )
    summary["status"] = "NEEDS_REVIEW" if summary["unresolved"] else "unchanged"
    if items:
        try:
            active = set()
            for row in items:
                indices = set(range(*row["output"]))
                if active & indices:
                    raise ValueError("Conflicting editable regions")
                active.update(indices)
            delivery = attempt(folder, plan, items, start + budget)
            summary.update(
                preview=str(delivery),
                reason="Requires human review of identity, timing and seams",
            )
            for path in [
                delivery,
                folder / "master.mp4",
                folder / "motion.json",
                *folder.glob("comparison*.mp4"),
            ]:
                summary["artifacts"][str(path)] = digest(path)
        except Exception as exc:
            summary.update(rejected=len(items), reason=str(exc))
        for row in items:
            row.update(
                status="rejected" if summary["rejected"] else "NEEDS_REVIEW",
                reason=summary["reason"],
            )
    if digest(plan["source"]) != plan["sha256"]:
        raise ValueError("Changed baseline")
    summary["seconds"] = time.monotonic() - start
    write(folder / "phase.json", {"phase": "finished"})
    write(folder / "decisions.json", rows)
    write(folder / "summary.json", summary)
    write(result, summary)
    return summary
