from video_factory.continuity import prompt
from video_factory.storage import DATA, read

PROFILE = read(DATA / "configs/h3.json")


MAX_FRAMES = 737


def compile_clips(scene, assets, g):
    """Keep short requests unchanged. Split oversized timelines into whole H3 windows."""
    fps = g["fps"]
    exact = scene["duration_seconds"] * fps
    total = round(exact)
    continued = scene.get("previous_frame", False)
    if continued:
        scene = dict(scene, starting_frame={"strategy": "continuation"})
    if total <= MAX_FRAMES - int(continued):
        if (
            not continued
            and (total >= 124 or total == 107 and not scene.get("_episode"))
            and (total - 5) % 17 == 0
        ):
            return [compile_request(scene, assets, g)]
        if (
            abs(total - exact) > 1e-7
            or g.get("frame_count", total) != total
            or total < 1
        ):
            raise ValueError("Invalid scene frame count")
        padded = max(124, 5 + 17 * ((total + int(continued) - 5 + 16) // 17))
        settings = dict(g, frame_count=padded)
        if settings["mode"] == "continuous":
            settings.setdefault("window_frames", padded)
        clip = compile_request(
            dict(scene, duration_seconds=padded / fps), assets, settings
        )
        clip.update(previous_frame=continued, keep_frames=total)
        return [clip]
    if abs(total - exact) > 1e-7 or g.get("frame_count", total) != total:
        raise ValueError("Timeline duration and total frame count must agree")
    window = g.get("window_frames", 481)
    if (window - 5) % 17 or g["mode"] == "segmented" or window < 124:
        raise ValueError("Long H3 scenes need a valid continuous or sliding window")
    # Reserve a frame for the shared boundary. Slice actions in scene time,
    # then rebase each prompt to its own zero-based clock.
    clips = []
    states = dict(scene.get("props", {}))
    for start in range(0, total, window - 1):
        stop = min(total, start + window - 1)
        part = dict(
            scene, actions=[], props=states.copy(), duration_seconds=window / fps
        )
        if stop < total:
            part.pop("ending_composition", None)
        if start:
            part.pop("opening_composition", None)
            part["starting_frame"] = {"strategy": "continuation"}
        elapsed = 0
        for action in scene["actions"]:
            end = elapsed + action["duration_seconds"]
            duration = min(end, stop / fps) - max(elapsed, start / fps)
            if duration > 1e-8:
                local = dict(action, duration_seconds=duration)
                if end > stop / fps + 1e-8:
                    local.pop("transitions", None)
                for key, transition in local.get("transitions", {}).items():
                    states[key] = transition["to"]
                part["actions"].append(local)
            elapsed = end
        settings = dict(
            g,
            mode="continuous",
            window_frames=window,
            frame_count=window,
            seed=g["seed"] + len(clips),
        )
        clip = compile_request(part, assets, settings)
        clip.update(keep_frames=stop - start, previous_frame=bool(start or continued))
        if start:
            clip["settings"]["prompt"] = (
                f"Continue from <Picture 1> at scene time {start / fps:g} seconds. Times below are local. "
                + clip["settings"]["prompt"]
            )
        clips.append(clip)
    return clips


def compile_request(scene, assets, g):
    fps = g["fps"]
    n = scene["duration_seconds"] * fps
    frames = g.get("frame_count", round(n))
    window = g.get("window_frames", frames)
    width, height = g["width"], g["height"]
    if "seed" not in g:
        raise ValueError("Set generation.seed")
    if g["steps"] != 8 or fps != 24:
        raise ValueError("H3 PDD profile requires 8 steps at 24 fps")
    if width % 32 or height % 32 or width * height > 2048**2:
        raise ValueError(
            "H3 dimensions must be multiples of 32 within a 2048 squared pixel budget"
        )
    if "aspect_ratio" in g:
        x, y = map(int, g["aspect_ratio"].split(":"))
        if width * y != height * x:
            raise ValueError("aspect_ratio conflicts with dimensions")
    if g["mode"] == "segmented":
        raise ValueError("Split segmented actions into scenes before planning")
    if (
        abs(n - frames) > 1e-7
        or frames < 107
        or frames > MAX_FRAMES
        or (frames - 5) % 17
        or (window - 5) % 17
        or window > 737
    ):
        raise ValueError(
            "H3 needs exact frame timing, 107 to 737 total frames in this adapter, 5 + 17k frames and windows up to 737. Try 481/24 seconds."
        )
    if g["mode"] == "continuous" and frames != window:
        raise ValueError("Continuous mode requires one full window")
    start = scene["starting_frame"]
    strategy = start["strategy"]
    refs = [assets[r["asset"]] for r in scene["references"]]
    if strategy == "reference_only" and not refs:
        raise ValueError("References required without a supplied start")
    if g["mode"] == "sliding_window":
        overlap = g["window_overlap"]
        if (
            window >= frames
            or not 0 < overlap < window
            or (overlap - 1) % 17
            or strategy == "reference_only"
        ):
            raise ValueError("Invalid sliding window, overlap or start strategy")
    resolution = f"{width}x{height}"
    opening = None
    if strategy == "generated":
        if not scene.get("opening_composition"):
            raise ValueError("Generated opening requires opening_composition")
        descriptions = [
            f"Reference {i}: {r['role']} - {r['description']}."
            for i, r in enumerate(scene["references"], 1)
        ]
        opening = dict(
            resolution=resolution,
            video_prompt_type="I" if refs else "",
            repeat_generation=1,
            seed=g["seed"],
            image_refs=refs,
            prompt=" ".join(
                descriptions
                + [
                    scene.get(k, "")
                    for k in (
                        "opening_composition",
                        "environment",
                        "visual_style",
                        "camera",
                        "lighting",
                    )
                ]
                + scene.get("constraints", [])
            ),
        )
    settings = dict(
        PROFILE["settings"],
        model_type=g["model"],
        resolution=resolution,
        force_fps=fps,
        num_inference_steps=g["steps"],
        seed=g["seed"],
        video_length=frames,
        sliding_window_size=window,
        sliding_window_overlap=g["window_overlap"],
        image_refs=refs,
        image_start=assets[start["asset"]] if strategy == "provided" else None,
        image_prompt_type="" if strategy == "reference_only" else "S",
        video_prompt_type="I" if refs else "",
        prompt=prompt(scene),
    )
    return dict(
        settings=settings,
        opening=opening,
        mode=g["mode"],
        native_audio=g["native_audio"],
    )


def preflight(report, settings, mode):
    tasks = report.get("tasks", [])
    if len(tasks) != 1:
        raise ValueError("Provider preflight did not report exactly one task")
    task = tasks[0]
    effective = task.get("settings", {})
    for key in (
        "model_type",
        "resolution",
        "force_fps",
        "num_inference_steps",
        "seed",
        "video_length",
        "sliding_window_size",
        "video_prompt_type",
        "image_prompt_type",
    ):
        if effective.get(key) != settings.get(key):
            raise ValueError("Provider changed requested " + key)
    inputs = task.get("inputs", [])
    if len([x for x in inputs if x.get("role") == "image_refs"]) != len(
        settings.get("image_refs") or []
    ):
        raise ValueError("Provider did not report all image references")
    if len([x for x in inputs if x.get("role") == "image_start"]) != (
        1 if settings.get("image_start") else 0
    ):
        raise ValueError("Provider did not report the requested start image")
    plan = task.get("window_plan") or {}
    windows = plan.get("windows", [])
    if plan.get("total_frames") != settings["video_length"]:
        raise ValueError("Provider window plan changes the requested duration")
    if mode in ("continuous", "segmented") and len(windows) != 1:
        raise ValueError("Provider window plan changes the requested generation mode")
    if mode == "sliding_window" and len(windows) < 2:
        raise ValueError("Provider did not plan sliding windows")
