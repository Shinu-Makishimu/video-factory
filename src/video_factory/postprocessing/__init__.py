"""Single-scene finishing. A new attempt never writes into a previous one."""

import copy
import hashlib
import json
import subprocess
import time
import uuid
from itertools import combinations
from math import ceil
from pathlib import Path

import jsonschema

from video_factory.audio import score, tts
from video_factory.providers.local import job
from video_factory.qa import qa
from video_factory.storage import DATA, digest, environment, read, write

from . import media


def fingerprint(data):
    def encode(x):
        if isinstance(x, Path):
            return [str(x), digest(x)]
        raise TypeError(x)

    return hashlib.sha256(
        json.dumps(data, sort_keys=True, default=encode).encode()
    ).hexdigest()


class Cache:
    def __init__(self, root, redo=None):
        self.root, self.redo = root, redo
        self.results = {}
        self.versions = {
            "ffmpeg": subprocess.check_output(
                ["ffmpeg", "-version"], text=True
            ).splitlines()[0]
        }
        self.version = environment().get("revision", "unknown")

    def stage(self, name, inputs, make):
        key = fingerprint([self.version, self.versions, inputs])
        base = self.root / name / key
        receipt = base / "latest.json"
        if receipt.exists() and self.redo != name:
            old = read(receipt)
            path = Path(old["path"])
            if path.is_file() and digest(path) == old["sha256"]:
                self.results[name] = old
                return path
        tmp = base / uuid.uuid4().hex[:10]
        tmp.mkdir(parents=True)
        record = dict(
            versions=self.versions,
            stage=name,
            key=key,
            wangp=self.version,
            inputs=json.loads(json.dumps(inputs, default=str)),
        )
        write(tmp / "stage.json", record)
        start = time.monotonic()
        try:
            path = make(tmp)
            record.update(
                path=str(path), sha256=digest(path), seconds=time.monotonic() - start
            )
        except Exception as exc:
            write(tmp / "error.json", dict(error=str(exc)))
            raise
        write(tmp / "stage.json", record)
        write(tmp / "commit.json", record)
        (tmp / "commit.json").replace(receipt)
        self.results[name] = record
        return path


def generate(folder, s, video=False):
    return job(folder / "model", json.loads(json.dumps(s, default=str)), video)


def talk(lip, w, h, frames):
    return dict(
        model_type="infinitetalk",
        prompt=lip["prompt"],
        seed=lip["seed"],
        resolution=f"{w}x{h}",
        video_length=frames,
        force_fps="25",
        sliding_window_size=81,
        num_inference_steps=lip.get("steps", 30),
        image_prompt_type="",
        audio_prompt_type="A",
        prompt_enhancer="",
    )


def guide_frames(duration):
    """Round up to a length the lip model accepts at 25 fps."""
    return max(33, 4 * ceil((duration * 25 - 1) / 4) + 1)


def follow(folder, guide, wav, lip, w, h, frames, **extra):
    """Redraw the guide video so that its mouth follows the recording."""
    audio = media.ff(folder / "guide.wav", "-i", wav, "-af", "apad", "-t", frames / 25)
    settings = talk(lip, w, h, frames)
    settings.update(
        **extra,
        video_guide=guide,
        video_prompt_type="GUV",
        audio_guide=audio,
        denoising_strength=lip.get("strength", 0.65),
    )
    return generate(folder, settings, True)


def native(folder, lip, lines):
    speakers = lip["speakers"]
    frames = lip["frames"]
    s = talk(lip, lip["width"], lip["height"], frames)
    s.update(image_refs=[lip["image"]], video_prompt_type="0KI")
    if len(speakers) == 2:
        s.update(model_type="infinitetalk_multi", audio_prompt_type="PAB")
    for k, speaker in enumerate(speakers):
        sub = folder / str(k)
        sub.mkdir()
        tracks = [x for x in lines if x[2]["speaker"] == speaker]
        s["audio_guide" if not k else "audio_guide2"] = media.mix(
            sub, tracks, frames / 25, {}
        )
    return generate(folder, s, True)


def patch(folder, src, wav, line, lip):
    _, _, w, h, _ = media.info(src)
    x, y, r, b = line["roi"]
    if not r * b or x + r > w or y + b > h:
        raise ValueError("Invalid mouth ROI")
    start = line["start"]
    duration = line["end"] - start
    frames = guide_frames(duration)
    if "tracked_face" in line:
        from .regions import tracked
        from .singing import perform

        side = 384
        return tracked(
            folder,
            src,
            line["tracked_face"],
            line["roi"],
            start,
            line["end"],
            side,
            lambda guide: perform(
                folder,
                guide,
                wav,
                dict(lip, face=[0, 0, side], mouth=[0, 0, side, side], guide_only=True),
            ),
        )
    guide = media.ff(
        folder / "guide.mp4",
        "-ss",
        start,
        "-i",
        src,
        "-an",
        "-vf",
        "fps=25,tpad=stop_mode=clone:stop_duration=2",
        "-frames:v",
        frames,
    )
    generated = follow(folder, guide, wav, lip, w, h, frames)
    if media.info(generated)[0] + 0.04 < duration:
        raise ValueError("Short generated interval")
    graph = f"[1:v]scale={w}:{h},crop={r}:{b}:{x}:{y},setpts=PTS-STARTPTS+{start}/TB[m];[0:v][m]overlay={x}:{y}:enable='gte(t,{start})*lt(t,{line['end']})':eof_action=pass[v]"
    return media.ff(
        folder / "patched.mp4",
        "-i",
        src,
        "-i",
        generated,
        "-filter_complex",
        graph,
        "-map",
        "[v]",
        "-an",
        "-crf",
        0,
    )


def effect(folder, p, t):
    d = t["end"] - t["start"]
    if d < 1:
        raise ValueError("MMAudio requires at least 1 second")
    segment = media.ff(
        folder / "segment.mp4",
        "-ss",
        t["start"],
        "-i",
        p,
        "-t",
        d,
        "-an",
        "-c:v",
        "libx264",
    )
    sound = generate(folder, dict(t, video=segment, duration=d))
    return media.peaked(folder, sound, t["peak"]) if "peak" in t else sound


def check_regions(lines, mode):
    """Reject mouth regions that cannot be tracked or that two speakers share."""
    for line in lines:
        if "tracked_face" in line:
            x, y, w, h = line["tracked_face"]
            if mode != "post" or "roi" not in line:
                raise ValueError("Tracked face requires post ROI")
            u, v, a, b = line["roi"]
            if (
                w != h
                or min(a, b) < 2
                or not (x <= u and y <= v and u + a <= x + w and v + b <= y + h)
            ):
                raise ValueError("Use square context around ROI")
    if mode == "post" and any("roi" not in t for t in lines):
        raise ValueError("Each speech interval requires ROI")
    if mode == "post":
        for t, other in combinations(lines, 2):
            if other["speaker"] == t["speaker"]:
                continue
            x, y, w, h = t["roi"]
            a, b, c, d = other["roi"]
            if (
                x < a + c
                and a < x + w
                and y < b + d
                and b < y + h
                and max(t["start"], other["start"]) < min(t["end"], other["end"])
            ):
                raise ValueError("Overlapping speaker regions")


def required_models(requests, mode, lip, music, effects, output):
    models = {
        r.get("provider") or r["model_type"] for r in requests if isinstance(r, dict)
    }
    if mode != "disabled":
        models.add(
            "infinitetalk_multi"
            if mode == "native" and len(lip["speakers"]) == 2
            else "infinitetalk"
        )
    if music.get("enabled") and music["provider"] != "file":
        models.add(music["model"])
    if "seedvr2" in output:
        models.add("seedvr2")
    for t in effects:
        if t["provider"] == "mmaudio":
            if t["end"] - t["start"] < 1:
                raise ValueError("MMAudio requires at least one second")
            models.add("mmaudio")
    return sorted(models)


def run(
    path,
    root=None,
    redo=None,
    validate=False,
    *,
    document=None,
    pending=False,
    files=None,
    native_source=None,
    steps=None,
):
    path = Path(path).resolve()
    spec = copy.deepcopy(document) if document is not None else read(path)
    original_spec = copy.deepcopy(spec)
    schema = read(DATA / "schemas/scenario.v3.schema.json")
    if not pending:
        jsonschema.Draft202012Validator(schema).validate(spec)
    if "scenario" in spec or pending and not validate:
        raise ValueError("Expected a compiled finishing request")

    def asset(name, base=path.parent):
        p = (base / name).resolve()
        if not p.is_file():
            raise FileNotFoundError(p)
        if files is not None:
            files[str(p)] = digest(p)
        return p

    profiles = spec.get("profiles", {})
    base = path.parent
    if isinstance(profiles, str):
        profile = asset(profiles)
        profiles = read(profile)
        base = profile.parent
        jsonschema.validate(profiles, schema["$defs"]["profiles"])
    for v in profiles.values():
        if "reference_audio" in v:
            v["reference_audio"] = asset(v["reference_audio"], base)
    lines = spec.get("dialogue", [])
    lip = spec.get("lip_sync", dict(mode="disabled"))
    mode = lip["mode"]
    o = spec.get("output", {})
    m = spec.get("mix", {})
    q = spec.get("qa", {})
    music = spec.get("music", {})
    effects = spec.get("effects", [])
    if ("width" in o) != ("height" in o) or o.get("interpolate") and "fps" not in o:
        raise ValueError("Incomplete resolution or interpolation settings")
    if ("source" in spec) + pending + (mode == "native") != 1:
        raise ValueError("Choose one video source")
    if mode != "disabled" and (not lines or not {"seed", "prompt"} <= lip.keys()):
        raise ValueError("Lip sync needs lines, prompt and seed")
    if mode == "native":
        lip["image"] = asset(lip["image"])
        if (
            set(lip["speakers"]) != {t["speaker"] for t in lines}
            or lip["frames"] % 4 != 1
        ):
            raise ValueError("Invalid speaker map or frame count")
    check_regions(lines, mode)
    if "source" in spec:
        src = asset(spec["source"])
    for t in lines + effects + o.get("overlays", []):
        if t["start"] >= t["end"]:
            raise ValueError("Invalid interval")
        if "file" in t:
            t["file"] = asset(t["file"])
    requests = [
        t["file"] if "file" in t else tts(profiles[t["speaker"]], t) for t in lines
    ]
    if music.get("enabled"):
        if "reference_audio" in music:
            music["reference_audio"] = asset(music["reference_audio"])
        music_input = (
            asset(music["file"]) if music["provider"] == "file" else score(music)
        )
    for t in effects:
        if t["provider"] == "file":
            t["file"] = asset(t["file"])
        elif not {"seed", "prompt"} <= t.keys():
            raise ValueError("MMAudio needs seed and prompt")
    if "semantic_contract" in q:
        raise ValueError(
            "Optional semantic inspector requires the archived integration"
        )
    if "source" in spec or mode == "native":
        limit = media.info(src)[0] if "source" in spec else lip["frames"] / 25
        if any(
            t["end"] > limit + 0.001 for t in lines + effects + o.get("overlays", [])
        ):
            raise ValueError("Interval exceeds video")
    if o.get("overlays") or o.get("burn"):
        o["font"] = environment().get("font")
        if not o["font"] or not o["font"].is_file():
            raise ValueError("Configure font for burn-in or overlays")
        if files is not None:
            files[str(o["font"])] = digest(o["font"])
    if validate:
        return required_models(requests, mode, lip, music, effects, o)
    root = Path(root or environment()["runs"] / "finish").resolve()
    cache = Cache(root, redo)
    stage = cache.stage
    lines_out = []
    for i, (t, request) in enumerate(zip(lines, requests)):
        wav = (
            request
            if isinstance(request, Path)
            else stage(f"tts{i}", request, lambda folder: generate(folder, request))
        )
        if not isinstance(request, Path) and media.length(wav) >= 59.95:
            raise ValueError("TTS hit duration cap")
        wav = stage(f"line{i}", [wav, t], lambda folder: media.speech(folder, wav, t))
        lines_out.append(("dialogue", wav, t))
    if mode == "native":
        src = stage(
            "video", [lip, lines_out], lambda folder: native(folder, lip, lines_out)
        )
    original = digest(src)
    d, f, w, h, a = media.info(src)
    for t in lines + effects + o.get("overlays", []):
        if t["end"] > d + 0.001:
            raise ValueError("Interval exceeds video")
    p = src
    if mode == "post":
        for i, (_, wav, t) in enumerate(lines_out):
            p = stage(
                f"lip{i}",
                [p, wav, t, lip],
                lambda folder: patch(folder, p, wav, t, lip),
            )
    tracks = lines_out.copy()
    step_report = []
    if m.get("native", 0):
        stream = media.info(native_source)[4] if native_source else a
        if not stream:
            raise ValueError("No native sound")
        track = native_source or src
        if steps:
            from . import footsteps

            track, step_report = footsteps.sync(
                stage, src, track, steps, f, stream, lines
            )
        tracks.append(("native", track, {}))
    elif steps:
        step_report = [dict(id=s["id"], status="native_disabled") for s in steps]
    for i, t in enumerate(effects):
        wav = (
            t["file"]
            if t["provider"] == "file"
            else stage(f"effect{i}", [p, t], lambda folder: effect(folder, p, t))
        )
        tracks.append((t.get("bus", "effects"), wav, t))
    if music.get("enabled"):
        wav = (
            music_input
            if isinstance(music_input, Path)
            else stage(
                "music", music_input, lambda folder: generate(folder, music_input)
            )
        )
        tracks.append(("music", wav, music))
    if "seedvr2" in o:
        request = dict(provider="seedvr2", video=p, size=[w, h], fps=f, **o["seedvr2"])
        p = stage("upscale", request, lambda folder: generate(folder, request, True))
        w, h = w * 2, h * 2
    events = [
        dict(start=t["start"], end=t["end"], text=t["text"])
        for t in lines
        if "text" in t
    ]
    if o.get("srt") and events:
        stage("srt", events, lambda folder: media.srt(folder, events))
    events = (events if o.get("burn") else []) + o.get("overlays", [])
    if events or set(o) & {"width", "fps", "codec", "crf", "preset"}:
        p = stage(
            "visual", [p, o, events], lambda folder: media.visual(folder, p, o, events)
        )
    total = media.info(p)[0]
    if any(t["start"] + media.length(wav) > total + 0.001 for _, wav, t in lines_out):
        raise ValueError("Export would truncate speech")
    mix = (
        stage(
            "mix",
            [tracks, total, m],
            lambda folder: media.mix(folder, tracks, total, m),
        )
        if tracks
        else None
    )
    bitrate = o.get("bitrate", "192k")
    args = (
        ["-i", mix, "-map", "0:v:0", "-map", "1:a:0", "-c:a", "aac", "-b:a", bitrate]
        if mix
        else ["-an", "-map", "0:v:0"]
    )
    final = stage(
        "export",
        [p, mix, bitrate],
        lambda folder: media.ff(
            folder / "final.mp4",
            "-i",
            p,
            *args,
            "-c:v",
            "copy",
            "-movflags",
            "+faststart",
        ),
    )
    expected = (d, o.get("fps", f), o.get("width", w), o.get("height", h), bool(mix))
    report = stage(
        "qa", [final, expected, q], lambda folder: qa(folder, final, expected, q)
    )
    if digest(src) != original:
        raise RuntimeError("Master checksum changed")
    if redo and redo not in cache.results:
        raise ValueError("Unknown or disabled stage " + redo)
    manifest = root / (uuid.uuid4().hex + ".json")
    write(
        manifest,
        dict(
            source=str(src),
            sha256=original,
            scenario=original_spec,
            stages=cache.results,
        ),
    )
    warnings = [
        read(p)
        for key, stage_data in cache.results.items()
        if key.startswith("lip")
        and (p := Path(stage_data["path"]).parent / "warning.json").exists()
    ]
    return dict(
        final=str(final),
        qa=str(report),
        manifest=str(manifest),
        **({"steps": step_report} if steps else {}),
        **({"alignment": warnings} if warnings else {}),
    )
