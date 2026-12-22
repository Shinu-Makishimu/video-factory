"""Compile every scene before any inference or output staging."""

from pathlib import Path

from PIL import Image

from video_factory import postprocessing
from video_factory.audio.master import measure
from video_factory.configuration import check
from video_factory.postprocessing.singing import validate as validate_singing
from video_factory.providers.h3 import PROFILE, compile_clips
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


def unit(doc, scene, path, assets, files):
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
        scene["_episode"] = len(doc["scenes"]) > 1 or "soundtrack" in doc
        validate_actions(scene)
        clips = compile_clips(scene, assets, g)
        request = clips[0]
        settings = request["settings"]
        for filename in settings["image_refs"] + [settings["image_start"]]:
            if filename:
                with Image.open(filename) as image:
                    image.verify()
        mix = finish.setdefault("mix", {})
        mix.setdefault("native", int(g["native_audio"]))
        if not g["native_audio"] and (mix["native"] or scene.get("dialogue")):
            raise ValueError("Enable native_audio for speech or native mix")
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
            item = unit(doc, scene, path, assets, files)
            if episode:
                item.update(start_frame=start_frame, frames=frame - start_frame)
            if master:
                item["samples"] = [
                    start + round(start_frame * rate / fps),
                    stop
                    if len(units) + 1 == len(doc["scenes"])
                    else start + round(frame * rate / fps),
                ]
            item["depends_on"] = [units[-1]["id"]] if item["previous_frame"] else []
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
