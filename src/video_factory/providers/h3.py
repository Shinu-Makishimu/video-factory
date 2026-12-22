from video_factory.continuity import prompt
from video_factory.storage import DATA, read

PROFILE = read(DATA / "configs/h3.json")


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
        or frames > 737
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
    if strategy != "provided" and not refs:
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
            video_prompt_type="I",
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
