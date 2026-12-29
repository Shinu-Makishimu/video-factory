import re
from pathlib import Path

from PIL import Image

from video_factory.continuity import bindings, prompt
from video_factory.continuity.sections import compose
from video_factory.storage import DATA, digest, read

PROFILE = read(DATA / "configs/h3.json")


AUDIO_GUIDES = ("audio_guide", "audio_guide2", "audio_guide3")
MIN_WINDOW = 124
MAX_WINDOW = 481
MAX_FRAMES = 737


def padded_length(needed):
    return max(MIN_WINDOW, 5 + 17 * ((needed - 5 + 16) // 17))


def validate_window(window, overlap):
    if (
        type(window) is not int
        or not MIN_WINDOW <= window <= MAX_WINDOW
        or (window - 5) % 17
    ):
        raise ValueError("H3 window must be 124 to 481 frames of the form 5 + 17k")
    if type(overlap) is not int or not 1 <= overlap <= 120 or (overlap - 1) % 17:
        raise ValueError("H3 overlap must be 1 to 120 frames of the form 1 + 17k")


def validate_timing(settings, mode):
    frames = settings["video_length"]
    window = settings["sliding_window_size"]
    validate_window(window, settings["sliding_window_overlap"])
    if (
        type(frames) is not int
        or not MIN_WINDOW <= frames <= MAX_FRAMES
        or (frames - 5) % 17
    ):
        raise ValueError("Invalid H3 request length")
    if mode == "continuous" and frames != window:
        raise ValueError("Continuous mode requires one full window")
    if mode == "sliding_window" and (
        window >= frames or settings["image_prompt_type"] != "S"
    ):
        raise ValueError("Invalid sliding window or start strategy")


def local_dialogue(scene, part, action, local, left, right):
    """Use the same word boundaries for adjacent slices of a spoken action."""
    for line in scene.get("dialogue", []):
        text = line["text"]
        if "action_id" in line or text not in action["action"]:
            continue
        duration = action["duration_seconds"]
        words = text.split()
        first = round(len(words) * left / duration)
        last = round(len(words) * right / duration)
        fragment = (
            text if first == 0 and last == len(words) else " ".join(words[first:last])
        )
        local["action"] = local["action"].replace(text, fragment)
        if fragment:
            part["dialogue"].append(dict(line, text=fragment))


def speech_windows(scene, fps, capacity, total):
    """Protect explicitly timed actions. Preserve legacy untimed scenarios."""
    lines = scene.get("dialogue", [])
    protected = []
    if any("action_id" in line for line in lines):
        actions = {a["id"]: a for a in scene["actions"]}
        seen = set()
        for line in lines:
            key = line.get("action_id")
            if key not in actions or key in seen:
                raise ValueError("Bind every line to a distinct existing action_id")
            seen.add(key)
            action = actions[key]
            if action.get("actors") and line["speaker"] not in action["actors"]:
                raise ValueError(f"Speaker absent from action {key}")
            if line["text"] in action["action"]:
                raise ValueError(f"Remove duplicate spoken text from action {key}")
            action["_speech"] = line
        elapsed = 0
        for key, action in actions.items():
            end = elapsed + action["duration_seconds"] * fps
            if key in seen:
                if max(abs(t - round(t)) for t in (elapsed, end)) > 1e-6:
                    raise ValueError(f"Align spoken action {key} to whole frames")
                if not 0 < round(end) - round(elapsed) <= capacity:
                    raise ValueError(
                        f"Split spoken action {key} at a sentence boundary"
                    )
                protected.append((round(elapsed), round(end)))
            elapsed = end
    start = 0
    while start < total:
        stop = min(total, start + capacity)
        for left, right in protected:
            if left < stop < right:
                stop = left
                break
        yield start, stop
        start = stop


def compile_clips(scene, assets, g):
    """Keep short requests unchanged. Split oversized timelines into whole H3 windows."""
    fps = g["fps"]
    exact = scene["duration_seconds"] * fps
    total = round(exact)
    continued = scene.get("previous_frame", False)
    if continued:
        scene = dict(scene, starting_frame={"strategy": "continuation"})
    if abs(total - exact) > 1e-7 or g.get("frame_count", total) != total or total < 1:
        raise ValueError("Timeline duration and total frame count must agree")
    window = g.get("window_frames", MAX_WINDOW)
    validate_window(window, g["window_overlap"])
    scene = dict(scene, actions=[dict(a) for a in scene["actions"]])
    if scene.get("speech_direction") and any(
        "action_id" not in line for line in scene.get("dialogue", [])
    ):
        raise ValueError("speech_direction requires action_id on every line")
    needed = total + int(continued)
    if g.get("dialogue") == "sound_first":
        if g["mode"] != "continuous" or needed > MAX_WINDOW:
            raise ValueError(
                "sound_first requires a single continuous H3 window (up to 481 frames)"
            )
        if scene.get("prompt_format") == "sections" and any(
            "action_id" not in line for line in scene["dialogue"]
        ):
            raise ValueError("sound_first sections require action_id on every line")
    windows = list(
        speech_windows(
            scene, fps, needed if needed <= MAX_WINDOW else window - 1, total
        )
    )
    if needed <= MAX_WINDOW:
        padded = padded_length(needed)
        clip = compile_request(
            dict(scene, duration_seconds=padded / fps),
            assets,
            dict(g, frame_count=padded),
        )
        if continued or padded != total:
            clip.update(previous_frame=continued, keep_frames=total)
        return [clip]
    if g["mode"] == "segmented":
        raise ValueError("Split segmented actions into scenes before planning")
    # Untimed lines without a matching action belong to the first prompt only.
    unbound = [
        line
        for line in scene.get("dialogue", [])
        if "action_id" not in line
        and not any(line["text"] in a["action"] for a in scene["actions"])
    ]
    # Reserve a frame for the shared boundary. Slice actions in scene time,
    # then rebase each prompt to its own zero-based clock.
    clips = []
    states = dict(scene.get("props", {}))
    for start, stop in windows:
        part = dict(
            scene,
            actions=[],
            dialogue=[] if start else unbound.copy(),
            props=states.copy(),
        )
        if stop < total:
            part.pop("ending_composition", None)
            part.pop("ending_frame", None)
        if start:
            part.pop("opening_composition", None)
            part["starting_frame"] = {"strategy": "continuation"}
        elapsed = 0
        for action in scene["actions"]:
            end = elapsed + action["duration_seconds"]
            duration = min(end, stop / fps) - max(elapsed, start / fps)
            if duration > 1e-8:
                local = dict(action, duration_seconds=duration)
                left = max(0, start / fps - elapsed)
                local_dialogue(scene, part, action, local, left, left + duration)
                if end > stop / fps + 1e-8:
                    local.pop("transitions", None)
                for key, transition in local.get("transitions", {}).items():
                    states[key] = transition["to"]
                part["actions"].append(local)
            elapsed = end
        length = padded_length(stop - start + 1)
        part["duration_seconds"] = length / fps
        settings = dict(
            g,
            mode="continuous",
            window_frames=length,
            frame_count=length,
            seed=g["seed"] + len(clips),
        )
        clip = compile_request(part, assets, settings)
        clip.update(keep_frames=stop - start, previous_frame=bool(start or continued))
        if start:
            cue = f"Continue from <Picture 1> at scene time {start / fps:g} seconds. Times below are local. "
            current = clip["settings"]
            if "[Shot 1] " in current["prompt"]:
                current["prompt"] = current["prompt"].replace(
                    "[Shot 1] ", "[Shot 1] " + cue, 1
                )
            else:
                current["prompt"] = cue + current["prompt"]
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
    if abs(n - frames) > 1e-7:
        raise ValueError("H3 needs exact frame timing")
    start = scene["starting_frame"]
    strategy = start["strategy"]
    ordered = bindings(scene)
    refs = [assets[r["asset"]] for _, r in ordered]
    if strategy == "reference_only" and not refs:
        raise ValueError("References required without a supplied start")
    ending = scene.get("ending_frame")
    if ending and strategy == "reference_only":
        raise ValueError("An ending frame needs a starting picture")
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
    lines = [a["_speech"] for a in scene["actions"] if "_speech" in a]
    speakers = dict.fromkeys(
        line["speaker"] for line in lines or scene.get("dialogue", [])
    )
    voices = {
        name: voice
        for name in speakers
        if (voice := scene.get("characters", {}).get(name, {}).get("voice_reference"))
    }
    if len(voices) > len(AUDIO_GUIDES):
        raise ValueError("H3 accepts at most 3 voice references per clip")
    if len(voices) > len(refs):
        raise ValueError(
            "H3 needs one reference image per voice reference (start and end excluded)"
        )
    write_prompt = compose if scene.get("prompt_format") == "sections" else prompt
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
        prompt=write_prompt(scene, ordered, voices),
    )
    if voices:
        settings.update(zip(AUDIO_GUIDES, voices.values()))
        settings["audio_prompt_type"] = "ABD"[: len(voices)]
    if ending:
        settings.update(image_end=assets[ending["asset"]], image_prompt_type="SE")
    validate_timing(settings, g["mode"])
    request = dict(
        settings=settings,
        opening=opening,
        mode=g["mode"],
        native_audio=g["native_audio"],
    )
    if g.get("dialogue") == "sound_first":
        request["sound_first"] = dict(
            prompt=write_prompt(scene, ordered, voices, kept=True),
            limit=g.get("draft_limit", 6),
            seed=g["seed"],
        )
    return request


def audio_mode(settings):
    flags = settings.get("audio_prompt_type", "")
    if any(
        k.startswith("audio_guide") and k not in AUDIO_GUIDES and v
        for k, v in settings.items()
    ):
        raise ValueError("Unexpected audio guide")
    guides = [k for k in AUDIO_GUIDES if settings.get(k)]
    if flags == "AS":
        if (
            guides != ["audio_guide"]
            or Path(settings["audio_guide"]).suffix.lower() != ".wav"
        ):
            raise ValueError("AS requires exactly one WAV audio_guide")
    elif flags != "ABD"[: len(guides)] or guides != list(AUDIO_GUIDES[: len(guides)]):
        raise ValueError("Invalid audio_prompt_type or audio guides")
    return flags


def without_pictures(request):
    """Drop the reference pictures. What the first frame shows needs no portrait.

    Asked for a portrait, the model sometimes puts it into the picture: as a second
    copy of a character or together with its studio backdrop.
    """
    if [k for k in AUDIO_GUIDES if request["settings"].get(k)] and not request.get(
        "kept_sha256"
    ):
        # A recorded voice is only accepted next to a picture.
        return request

    def plain(text):
        text = re.sub(r"\n[^\n]* is also shown in <Picture \d+>: [^\n]*", "", text)
        text = re.sub(r" is from <Picture \d+>: [\w-]+ - ", " is ", text)
        return re.sub(r",? from <Picture \d+>: [\w-]+ - [^\n]*", ".", text)

    prompt = plain(request["settings"]["prompt"])
    result = dict(
        request,
        settings=dict(
            request["settings"], image_refs=[], video_prompt_type="", prompt=prompt
        ),
    )
    if "sound_first" in request:
        first = request["sound_first"]
        result["sound_first"] = dict(first, prompt=plain(first["prompt"]))
    if "canonical_sha256" in request:
        result["canonical_sha256"] = []
    return result


def check_resolved(request, settings):
    planned = request["settings"]
    audio = request.get("audio_sha256", {})
    kept = request.get("kept_sha256")
    flags = "AS" if kept else "ABD"[: len(audio)]
    if kept and (
        audio != {"audio_guide": kept}
        or settings["prompt"] != request.get("sound_first", {}).get("prompt")
    ):
        raise ValueError("Changed kept audio or prompt")
    audio_mode(settings)
    if set(audio) != set(AUDIO_GUIDES[: len(audio)]):
        raise ValueError("Invalid audio hashes")
    if any(s.get("audio_prompt_type", "") != flags for s in (planned, settings)):
        raise ValueError("Changed audio prompt type")
    for i, key in enumerate(AUDIO_GUIDES):
        value = settings.get(key)
        if (
            value != planned.get(key)
            or bool(value) != (i < len(audio))
            or (value and digest(value) != audio.get(key))
        ):
            raise ValueError("Changed audio binding " + key)
    refs = settings["image_refs"]
    start = settings.get("image_start")
    if bool(start) != ("S" in planned["image_prompt_type"]) or (
        planned.get("image_start") and start != planned["image_start"]
    ):
        raise ValueError("Missing or conflicting effective opening")
    if settings.get("image_end") != planned.get("image_end"):
        raise ValueError("Missing or conflicting ending")
    offset = len(planned["image_prompt_type"])
    labels = re.findall(r"<Picture (\d+)>: ([\w-]+) - ", settings["prompt"])
    if (
        refs != planned["image_refs"]
        or settings["prompt"] != planned["prompt"]
        or [int(i) for i, _ in labels]
        != list(range(offset + 1, offset + 1 + len(refs)))
        or any(
            role not in {"character", "environment", "prop", "other"}
            for _, role in labels
        )
        or any(
            not 1 <= int(i) <= len(refs) + offset
            for i in re.findall(r"<Picture (\d+)>", settings["prompt"])
        )
    ):
        raise ValueError("Invalid ordered picture bindings")
    if request.get("opening") and request["opening"]["image_refs"] != refs:
        raise ValueError("Opening references differ from video bindings")
    hashes = [digest(p) for p in refs]
    if hashes != request.get("canonical_sha256", hashes):
        raise ValueError("Changed reference binding")
    if start:
        with Image.open(start) as image:
            image.verify()
    return dict(opening=digest(start) if start else "not applicable", references=hashes)


def located(value, root):
    """Resolve the provider's @outputs alias so equal files compare equal."""
    if isinstance(value, list):
        return [located(v, root) for v in value]
    if not isinstance(value, str) or root is None:
        return value
    if value.startswith("@outputs/"):
        value = Path(root) / value.removeprefix("@outputs/")
    return Path(value).resolve()


def whole_prompt(settings):
    """Every other provider mode cuts the prompt at line breaks and drops the rest."""
    kind = settings.get("multi_prompts_gen_type", "FG")
    if kind != "FG" and "\n" in settings.get("prompt", "").strip():
        raise ValueError(f"Prompt mode {kind} would film only the first line")


def preflight(report, settings, mode, root=None):
    validate_timing(settings, mode)
    whole_prompt(settings)
    tasks = report.get("tasks", [])
    if len(tasks) != 1:
        raise ValueError("Provider preflight did not report exactly one task")
    task = tasks[0]
    effective = task.get("settings", {})
    for key in ("image_refs", "image_start", "image_end"):
        if key in effective and located(effective[key], root) != located(
            settings.get(key), root
        ):
            raise ValueError("Provider changed binding " + key)
    if "prompt" in effective and effective["prompt"] != settings.get("prompt"):
        raise ValueError("Provider changed binding prompt")
    for key in (
        "model_type",
        "resolution",
        "force_fps",
        "num_inference_steps",
        "seed",
        "video_length",
        "sliding_window_size",
        "sliding_window_overlap",
        "video_prompt_type",
        "image_prompt_type",
        "multi_prompts_gen_type",
    ):
        if effective.get(key) != settings.get(key):
            raise ValueError("Provider changed requested " + key)
    inputs = task.get("inputs", [])
    flags = audio_mode(settings)
    if any(
        x.get("role", "").startswith("audio_guide") and x["role"] not in AUDIO_GUIDES
        for x in inputs
    ):
        raise ValueError("Unexpected provider audio guide")
    if (
        effective.get("audio_prompt_type", "") != flags
        or task.get("active_modes", {}).get("audio_prompt_type", flags) != flags
    ):
        raise ValueError("Provider changed audio_prompt_type")
    if flags and effective.get("prompt") != settings["prompt"]:
        raise ValueError("Provider did not report the voice reference prompt")
    for key in AUDIO_GUIDES:
        expected = located(settings.get(key), root)
        reported = [
            located(x.get("path"), root) for x in inputs if x.get("role") == key
        ]
        if located(effective.get(key), root) != expected or reported != (
            [expected] if expected else []
        ):
            raise ValueError("Provider changed or did not report " + key)
        if (
            root
            and expected
            and expected.parent == Path(root).resolve() / "factory-inputs"
        ):
            if not expected.is_file() or digest(expected) != expected.stem:
                raise ValueError("Changed staged audio binding " + key)
    audio_mode(effective)
    if len([x for x in inputs if x.get("role") == "image_refs"]) != len(
        settings.get("image_refs") or []
    ):
        raise ValueError("Provider did not report all image references")
    if len([x for x in inputs if x.get("role") == "image_start"]) != (
        1 if settings.get("image_start") else 0
    ):
        raise ValueError("Provider did not report the requested start image")
    if settings.get("image_end") and not any(
        x.get("role") == "image_end" for x in inputs
    ):
        raise ValueError("Provider did not report the requested end image")
    plan = task.get("window_plan") or {}
    windows = plan.get("windows", [])
    if any(
        w.get("generated_frames", 0) > settings["sliding_window_size"] for w in windows
    ):
        raise ValueError("Provider planned an oversized H3 window")
    if plan.get("total_frames") != settings["video_length"]:
        raise ValueError("Provider window plan changes the requested duration")
    if mode in ("continuous", "segmented") and len(windows) != 1:
        raise ValueError("Provider window plan changes the requested generation mode")
    if mode == "sliding_window" and len(windows) < 2:
        raise ValueError("Provider did not plan sliding windows")
