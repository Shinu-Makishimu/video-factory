"""Compile every scene before any inference or output staging."""

from copy import deepcopy
from pathlib import Path

from PIL import Image

from video_factory import postprocessing
from video_factory.audio.master import measure
from video_factory.configuration import check
from video_factory.continuity.bible import resolve, visual_plan
from video_factory.postprocessing.singing import validate as validate_singing
from video_factory.providers.h3 import AUDIO_GUIDES, PROFILE, compile_clips
from video_factory.storage import digest, read


def validate_actions(scene):
    characters = scene["characters"]
    refs = {r["asset"] for r in scene["references"] if r["role"] == "character"}
    for name, char in characters.items():
        if set(char.get("reference_assets", [])) - refs:
            raise ValueError(f"Missing character reference for {name}")
    states = dict(scene.get("props", {}))
    seen = set()
    for action in scene["actions"]:
        if action["id"] in seen:
            raise ValueError("Duplicate action ID")
        seen.add(action["id"])
        if set(action.get("actors", [])) - characters.keys():
            raise ValueError("Unknown actor")
        for key, t in action.get("transitions", {}).items():
            if states.get(key) != t["from"]:
                raise ValueError(f"Unexpected state of {key}")
            states[key] = t["to"]
    if (
        abs(
            sum(a["duration_seconds"] for a in scene["actions"])
            - scene["duration_seconds"]
        )
        > 1e-7
    ):
        raise ValueError("Action durations must sum to scene duration")
    for line in scene.get("dialogue", []):
        if line["speaker"] not in characters:
            raise ValueError("Unknown native speaker " + line["speaker"])


def dialogue_slots(scene):
    """Return authored local time ranges, in performance order."""
    lines = {
        line["action_id"]: line
        for line in scene.get("dialogue", [])
        if "action_id" in line
    }
    start = 0
    for action in scene.get("actions", []):
        end = start + action["duration_seconds"]
        if line := lines.get(action["id"]):
            yield line, start, end
        start = end


def step_slots(scene, speech):
    """Keep timing out of the generation request. Protect untimed speech globally."""
    actions = scene.get("actions", [])
    spoken = {line.get("action_id") for line in scene.get("dialogue", [])}
    unknown = spoken - {action["id"] for action in actions}
    start = 0
    for action in actions:
        end = start + action["duration_seconds"]
        if action.get("steps"):
            yield dict(
                id=action["id"],
                start=start,
                end=end,
                dialogue=bool(
                    unknown or action["id"] in spoken or speech == "allow_extra"
                ),
            )
        start = end


def unit(doc, scene, path, assets, files, speech=None):
    duration = scene["duration_seconds"]
    finish = dict(version=3, **scene.get("finish", {}))
    lip = finish.get("lip_sync", {})
    request = None
    if "source" in finish or lip.get("mode") == "native":
        if set(scene) - {"finish", "id", "duration_seconds", "transition", "singing"}:
            raise ValueError(
                "Source and InfiniteTalk scenes cannot also specify H3 direction"
            )
        length = (
            postprocessing.media.info((path.parent / finish["source"]).resolve())[0]
            if "source" in finish
            else lip["frames"] / 25
        )
        if abs(duration - length) > 0.001:
            raise ValueError(f"Use source duration {length}")
        if lip.get("mode") == "native":
            with Image.open(path.parent / lip["image"]) as image:
                image.verify()
    else:
        if not {"actions", "starting_frame"} <= scene.keys():
            raise ValueError("Supply actions and starting_frame or finish.source")
        g = {**PROFILE["generation"], **doc.get("generation", {})}
        if "preset" in scene:
            g.update(doc.get("presets", {})[scene["preset"]])
        g.update(scene.get("generation", {}))
        scene.setdefault("references", [])
        characters = doc.get("characters", {})
        scene["characters"] = {
            name: characters[name] for name in scene.get("cast", characters)
        }
        if "bible" in doc:
            for name, look in scene.pop("_appearance", {}).items():
                if name in scene["characters"]:
                    scene["characters"][name] = dict(
                        scene["characters"][name], appearance=look
                    )
        scene["_episode"] = len(doc["scenes"]) > 1 or "soundtrack" in doc
        validate_actions(scene)
        if not scene.get("dialogue") or speech == "allow_extra":
            g.pop("dialogue", None)
        clips = compile_clips(scene, assets, g)
        for clip in clips:
            for key in AUDIO_GUIDES:
                if voice := clip["settings"].get(key):
                    if voice not in files:
                        files[voice] = digest(voice)
                    clip.setdefault("audio_sha256", {})[key] = files[voice]
        request = clips[0]
        settings = request["settings"]
        ends = [c["settings"].get("image_end") for c in clips]
        for filename in settings["image_refs"] + [settings["image_start"], *ends]:
            if filename:
                with Image.open(filename) as image:
                    image.verify()
        mix = finish.setdefault("mix", {})
        mix.setdefault("native", int(g["native_audio"]))
        if not g["native_audio"] and (mix["native"] or scene.get("dialogue")):
            raise ValueError("Enable native_audio for speech or native mix")
    for line in scene.get("dialogue", []):
        if "replacement_file" in line and "action_id" not in line:
            raise ValueError("An audio replacement requires action_id")
    for line, start, end in dialogue_slots(scene):
        if "replacement_file" in line:
            rate, samples = measure((path.parent / line["replacement_file"]).resolve())
            if samples <= 0 or samples > round((end - start) * rate):
                raise ValueError(
                    f"Replacement must fit spoken action {line['action_id']}"
                )
            tracks = finish.setdefault("dialogue", [])
            if any(t["start"] < end and t["end"] > start for t in tracks):
                raise ValueError("Audio replacement overlaps dialogue")
            tracks.append(
                dict(
                    speaker=line["speaker"],
                    file=line["replacement_file"],
                    start=start,
                    end=end,
                    fit="error",
                )
            )
    if "soundtrack" in doc:
        if lip.get("mode", "disabled") != "disabled" or any(
            finish.get(k) for k in ("dialogue", "effects", "music")
        ):
            raise ValueError(
                "Master soundtrack cannot be combined with generated speech, effects or music"
            )
        finish.setdefault("mix", {})["native"] = 0
    for event in (
        finish.get("dialogue", [])
        + finish.get("effects", [])
        + finish.get("output", {}).get("overlays", [])
    ):
        if event["end"] > duration + 0.001:
            raise ValueError("Event exceeds scene duration")
    models = postprocessing.run(
        path, document=finish, validate=True, pending=request is not None, files=files
    )
    singing = scene.get("singing")
    if singing:
        if "soundtrack" not in doc:
            raise ValueError("Singing requires a soundtrack")
        if request:
            w, h = map(int, settings["resolution"].split("x"))
        else:
            _, _, w, h, _ = postprocessing.media.info(path.parent / finish["source"])
        if set(finish.get("output", {})) & {"width", "height", "seedvr2"}:
            raise ValueError("Singing requires original geometry")
        validate_singing(singing, w, h)
        models.append("infinitetalk")
    return dict(
        **({"singing": singing} if singing else {}),
        models=models,
        id=scene["id"],
        duration_seconds=duration,
        request=request,
        **({"continuations": clips[1:]} if request and len(clips) > 1 else {}),
        finish=finish,
        previous_frame=scene.get("previous_frame", False),
        **(
            {"previous_scene": scene["previous_scene"]}
            if "previous_scene" in scene
            else {}
        ),
        **(
            {"background": str(assets[scene["background"]])}
            if "background" in scene
            else {}
        ),
        transition=scene.get("transition", "cut"),
    )


def remaining(events, total):
    for i, event in enumerate(events):
        if event["duration_seconds"] == "remaining":
            if i != len(events) - 1 or total <= 0:
                raise ValueError("Only the final positive interval may use remaining")
            event["duration_seconds"] = total
        total -= event["duration_seconds"]


def plan(path):
    path = Path(path).resolve()
    doc = read(path)
    check(doc)
    for name, character in doc.get("characters", {}).items():
        if voice := character.get("voice_reference"):
            sample = Path(voice)
            if sample.anchor:
                raise ValueError(f"{name}.voice_reference must be scenario-relative")
            sample = (path.parent / sample).resolve()
            try:
                rate, samples = measure(sample, check_format=True)
            except (OSError, ValueError) as exc:
                raise ValueError(f"{name}.voice_reference: {exc}") from exc
            if not 2 * rate <= samples <= 15 * rate:
                raise ValueError(f"{name}.voice_reference must be 2 to 15 seconds")
            character["voice_reference"] = str(sample)
    master = None
    if track := doc.get("soundtrack"):
        audio = (path.parent / track["file"]).resolve()
        rate, samples = measure(audio)
        start = round(track.get("start_seconds", 0) * rate)
        duration = doc.setdefault("duration_seconds", (samples - start) / rate)
        stop = start + round(duration * rate)
        if not start < stop <= samples or duration > 600:
            raise ValueError(
                "Soundtrack interval outside available samples or 600 second limit"
            )
        master = dict(path=str(audio), rate=rate, start=start, end=stop)
    remaining(doc["scenes"], doc["duration_seconds"])
    for scene in doc["scenes"]:
        if "actions" in scene:
            remaining(scene["actions"], scene["duration_seconds"])
    if (
        abs(sum(s["duration_seconds"] for s in doc["scenes"]) - doc["duration_seconds"])
        > 1e-7
    ):
        raise ValueError("Scene durations must sum to total duration")
    assets = {
        k: str((path.parent / v).resolve()) for k, v in doc.get("assets", {}).items()
    }
    files = {p: digest(p) for p in assets.values()}
    if master:
        files[str(audio)] = digest(audio)
    state = deepcopy(doc.get("bible", {}).get("initial", {}))
    units = []
    elapsed = 0
    frame = 0
    settings = doc.get("generation", {})
    fps = settings.get("fps", 24)
    canvas = {}
    if "width" in settings and "height" in settings:
        canvas = {"canvas": [settings["width"], settings["height"]]}
    episode = bool(master or len(doc["scenes"]) > 1)
    ids = set()
    for scene in doc["scenes"]:
        name = scene["id"]
        if name in ids or (not ids and scene.get("previous_frame")):
            raise ValueError(f"Duplicate ID or missing predecessor for {name}")
        ids.add(name)
        try:
            shown = scene.pop("opening_shows_cast", False)
            speech = scene.pop("speech_check", None)
            checks = scene.pop("checks", [])
            for question in checks:
                if isinstance(question["is"], float):
                    question["is"] = int(question["is"])
                at = question.get("at")
                if isinstance(at, (int, float)) and not at < scene["duration_seconds"]:
                    raise ValueError("Check time outside scene")
                if isinstance(at, list) and not (
                    at[0] < at[1] <= scene["duration_seconds"] + 0.001
                ):
                    raise ValueError("Check span outside scene")
            start_frame = frame
            elapsed += scene["duration_seconds"]
            frame = round(elapsed * fps)
            if episode and frame <= start_frame:
                raise ValueError("Scene shorter than one frame")
            if episode and "actions" in scene:
                delta = (frame - start_frame) / fps - scene["duration_seconds"]
                scene["duration_seconds"] += delta
                scene["actions"][-1]["duration_seconds"] += delta
                if scene["actions"][-1]["duration_seconds"] <= 0:
                    raise ValueError("Last action too short after frame rounding")
            visual = scene.pop("visual", None)
            expected = None
            if "state" in scene and ("bible" not in doc or "actions" not in scene):
                raise ValueError("State requires H3 and bible")
            if "bible" in doc and "actions" in scene:
                if visual is not None:
                    scene["visual"] = visual
                expected = resolve(doc, scene, state, assets)
                scene["_appearance"] = state.get("appearance", {}).copy()
                scene.pop("visual", None)
            item = unit(doc, scene, path, assets, files, speech)
            if (item["request"] or {}).get("sound_first"):
                speech = "script"
            if steps := list(step_slots(scene, speech)):
                item["steps"] = steps
            if scene.get("prompt_format") == "sections" and not any(
                action.get("camera") for action in scene["actions"]
            ):
                item["held_camera"] = True
                if "lasting" in scene and not any(
                    a.get("lighting") for a in scene["actions"]
                ):
                    changes = any(a.get("transitions") for a in scene["actions"])
                    item["lasting"] = "review" if changes else scene["lasting"]
            if speech:
                item["speech_check"] = speech
                item["dialogue"] = scene.get("dialogue", [])
                item["actions"] = [
                    dict(id=a["id"], duration_seconds=a["duration_seconds"])
                    for a in scene["actions"]
                ]
            if checks:
                item["checks"] = checks
            if shown and item["request"] and "continuations" not in item:
                item["opening_shows_cast"] = True
            if expected:
                item["expected"] = expected
                for clip in [item["request"], *item.get("continuations", [])]:
                    clip["canonical_sha256"] = [
                        files[p] for p in clip["settings"]["image_refs"]
                    ]
            if visual is not None:
                visual_fps = scene.get("finish", {}).get("output", {}).get("fps")
                if not visual_fps:
                    visual_fps = (
                        24
                        if item["request"]
                        else (
                            postprocessing.media.info(
                                path.parent / item["finish"]["source"]
                            )[1]
                            if "source" in item["finish"]
                            else 25
                        )
                    )
                item["visual"] = visual_plan(
                    {"visual": visual},
                    assets,
                    files,
                    round(visual_fps * scene["duration_seconds"]),
                )
                cursor = 0
                boundaries = []
                if item.get("continuations"):
                    for clip in [item["request"], *item["continuations"][:-1]]:
                        cursor += clip["keep_frames"]
                        boundaries.append(round(cursor * visual_fps / 24))
                item["boundaries"] = boundaries
                elapsed_action = 0
                for action in scene.get("actions", []):
                    action_start = round(elapsed_action * visual_fps)
                    elapsed_action += action["duration_seconds"]
                    if action.get("lighting"):
                        visual.setdefault("lighting_changes", []).append(
                            [action_start, round(elapsed_action * visual_fps)]
                        )
                    if action.get("camera"):
                        item.setdefault("camera_moves", []).append(
                            [action_start, round(elapsed_action * visual_fps)]
                        )
                    if (
                        action.get("transitions")
                        or action.get("camera")
                        or action.get("lighting")
                    ):
                        item.setdefault("intentional", []).append(
                            round(elapsed_action * visual_fps)
                        )
            if episode:
                item.update(start_frame=start_frame, frames=frame - start_frame)
            if master:
                item["samples"] = [
                    start + round(start_frame * rate / fps),
                    stop
                    if len(units) + 1 == len(doc["scenes"])
                    else start + round(frame * rate / fps),
                ]
            if "background" in item and not item["previous_frame"]:
                raise ValueError("background needs previous_frame")
            source = item.get("previous_scene")
            if source and (
                not item["previous_frame"] or source not in {u["id"] for u in units}
            ):
                raise ValueError(
                    "previous_scene needs previous_frame and an earlier scene"
                )
            if source and source == units[-1]["id"]:
                del item["previous_scene"]
            item["depends_on"] = (
                [source or units[-1]["id"]] if item["previous_frame"] else []
            )
            units.append(item)
        except KeyError as exc:
            raise ValueError(
                f"{name}: missing field, preset, profile or asset {exc}"
            ) from exc
        except Exception as exc:
            raise ValueError(f"Invalid scene {name}: {exc}") from exc
    return dict(
        **({"soundtrack": master} if master else {}),
        **({"fps": fps, **canvas} if episode else {}),
        source=str(path),
        scenario_sha256=digest(path),
        files=files,
        duration_seconds=doc["duration_seconds"],
        units=units,
    )
