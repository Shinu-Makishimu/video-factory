"""Bounded scene-local attempts. Publish only measured improvements."""

from pathlib import Path

from video_factory.audio.master import pcm_hash
from video_factory.providers import ripple, vision
from video_factory.qa import qa
from video_factory.qa.visual import scan
from video_factory.storage import digest, read

from . import media
from .regions import encode, stabilize, verify_timeline


def improves(before, after, technical, new):
    if (
        after["unavailable"]
        or before["unavailable"]
        or set(before["performed"]) - set(after["performed"])
    ):
        return False
    if any(flag not in technical["flags"] for flag in new["flags"]):
        return False

    def scores(report):
        return {
            (
                f["check"],
                tuple(f["frames"]),
                f["evidence"].get("track") if isinstance(f["evidence"], dict) else None,
            ): f["score"]
            for f in report["findings"]
        }

    old = scores(before)
    current = scores(after)
    if any(value > old.get(key, 0) + 0.0001 for key, value in current.items()):
        return False
    if (after["mean_flicker"] or 0) > (before["mean_flicker"] or 0) + 0.01:
        return False
    return sum(current.values()) < sum(old.values()) or (
        after["mean_flicker"] or 0
    ) + 0.01 < (before["mean_flicker"] or 0)


def review(cache, unit, src, result, predecessor=None):
    for finding in result.get("alignment", []):
        finding["scene"] = unit["id"]
    if "visual" not in unit:
        return src
    cfg = unit["visual"]
    duration, fps, w, h, a = media.info(src)
    expected = [duration, fps, w, h, bool(a)]
    q = unit["finish"].get("qa", {})
    original = digest(src)

    def inspect(path):
        report = cache.stage(
            "technical", [path, expected, q], lambda tmp: qa(tmp, path, expected, q)
        )
        technical = read(report)
        paths, errors = vision.observe(cache, path, technical["frames"], cfg)
        inputs = [
            path,
            unit["id"],
            cfg,
            unit.get("expected"),
            unit.get("boundaries"),
            unit.get("intentional"),
            unit.get("camera_moves"),
            paths,
            errors,
            predecessor,
            "visual-2",
        ]
        visual = cache.stage(
            "continuity",
            inputs,
            lambda tmp: scan(
                tmp, path, technical["frames"], unit, paths, errors, predecessor
            ),
        )
        return report, technical, visual, read(visual)

    selected = src
    report, tech, index, before = inspect(src)
    count = tech["frames"]
    decisions = []
    result.update(original=str(src), initial_visual=str(index), repairs=decisions)
    policy = cfg.get("policy", "report")
    for rule in cfg.get("repairs", []):
        if policy == "report" or len(decisions) >= cfg.get("attempts", 1):
            break
        if policy == "failed" and not any(
            f["frames"][0] < rule["end"]
            and f["frames"][1] > rule["start"]
            and (
                rule["kind"] == "ripple"
                or f["check"] in ("flicker", "colour", "exposure")
            )
            for f in before["findings"]
        ):
            continue
        record = dict(
            rule=rule, source=str(selected), before=str(index), accepted=False
        )
        decisions.append(record)
        try:
            if rule["end"] > count:
                raise ValueError("Repair exceeds decoded frames")
            if rule["kind"] == "ripple":
                calibration = ripple.profile()
                path = cache.stage(
                    "ripple",
                    [selected, rule, calibration],
                    lambda tmp: ripple.repair(tmp, selected, count, rule, calibration),
                )
            else:
                cuts = cfg.get("cuts", []) + unit.get("intentional", [])
                lighting = cfg.get("lighting_changes", [])
                mask_index = None
                if "track" in rule:
                    mask_index = Path(before["observed"][rule["track"]])
                    if any(
                        f["check"] in ("tracking_loss", "duplicate", "drift")
                        and f["evidence"]["track"] == rule["track"]
                        and f["frames"][0] < rule["end"]
                        and f["frames"][1] > rule["start"]
                        for f in before["findings"]
                    ):
                        raise ValueError("Unreliable regional track")
                path = cache.stage(
                    "colour",
                    [selected, rule, cuts, lighting, mask_index],
                    lambda tmp: encode(
                        tmp / "colour.mp4",
                        selected,
                        stabilize(selected, count, rule, cuts, lighting, mask_index),
                        count,
                    ),
                )
            record["candidate"] = str(path)
            checked, new, observed, after = inspect(path)
            record.update(
                after=str(observed),
                technical=str(checked),
                flicker=[before["mean_flicker"], after["mean_flicker"]],
            )
            if new["frames"] != count or any(
                abs(new[k] - tech[k]) > 0.00001 for k in ("seconds", "fps")
            ):
                raise ValueError("Timeline changed")
            verify_timeline(selected, path, rule, count)
            if a and (
                pcm_hash(src) != pcm_hash(path)
                or any(abs(new[k] - tech[k]) > 0.00001 for k in ("offset", "drift"))
            ):
                raise ValueError("Audio changed")
            if not improves(before, after, tech, new):
                raise ValueError("No verified improvement without regression")
            selected, report, tech, index, before = path, checked, new, observed, after
            record.update(
                accepted=True, reason="Improved measured continuity without new flags"
            )
        except Exception as exc:
            record["reason"] = str(exc)
    if digest(src) != original:
        raise ValueError("Source changed")
    result.update(
        selected=str(selected),
        visual_qa=str(index),
        findings=before["findings"],
        unavailable=before["unavailable"],
    )
    if selected != src:
        result.update(final=str(selected), qa=str(report))
    return selected
