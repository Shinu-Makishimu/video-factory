"""Native take checks and advisory transcription of completed runs."""

import re
import unicodedata
from difflib import SequenceMatcher
from itertools import pairwise
from pathlib import Path

import numpy as np

from video_factory.planner import dialogue_slots
from video_factory.postprocessing import media
from video_factory.qa import hybrid
from video_factory.qa.speech_chain import normalize, reactions, words
from video_factory.storage import digest, environment, read


def compare(scene, transcript):
    return comparison(scene, transcript, words)[0]


def comparison(scene, transcript, tokenize):
    lines = scene.get("dialogue", [])
    slots = list(dialogue_slots(scene))
    script = (
        [dict(line, start=start, end=end) for line, start, end in slots]
        if slots
        else lines
    )
    expected = []
    owners = []
    for i, line in enumerate(script):
        tokens = tokenize(line["text"])
        expected.extend(tokens)
        owners.extend([i] * len(tokens))
    observed = tokenize(transcript)
    changes = []
    matched = set()
    for op, i, j, k, stop in SequenceMatcher(
        None, expected, observed, autojunk=False
    ).get_opcodes():
        if op == "equal":
            matched.update(owners[i:j])
            continue
        indices = owners[i:j] if i < j else owners[max(0, i - 1) : i + 1]
        changes.append(
            dict(
                kind=op,
                expected=expected[i:j],
                heard=observed[k:stop],
                lines=sorted(set(indices)),
            )
        )
    return (
        dict(
            scene=scene["id"],
            script=script,
            transcript=transcript,
            changes=changes,
            needs_review=bool(changes),
        ),
        len(expected),
        len(matched),
    )


def windows(unit):
    """Listen across pauses, splitting only for language changes or Whisper's limit."""
    lines = unit.get("dialogue", [])
    timed = list(dialogue_slots(unit))
    languages = {line["language"] for line in lines}
    language = next(iter(languages)) if len(languages) == 1 else ""
    changes = []
    if timed and len(timed) == len(lines):
        language = timed[0][0]["language"]
        changes = [(start, line["language"]) for line, start, _ in timed[1:]]
    start = 0
    for end, following in [*changes, (unit["duration_seconds"], None)]:
        if following == language:
            continue
        while start < end:
            stop = min(start + 30, end)
            yield dict(scene=unit["id"], start=start, end=stop, language=language)
            start = stop
        language = following


def characters(text):
    # Unsegmented scripts can pack a sentence into one regex word. Keep
    # combining marks with their base letters even across word boundaries.
    result = []
    for char in normalize(text):
        if unicodedata.category(char).startswith("M") and result:
            result[-1] += char
        elif char.isalnum():
            result.append(char)
    return result


def grade(unit, rows):
    heard = []
    for row in rows:
        if row["spans"] and row["no_speech"] < 0.45 and row["logprob"] > -1:
            heard.append(row["heard"])
    transcript = " ".join(heard).strip()
    extra = unit["speech_check"] == "allow_extra"
    script = unit.get("dialogue", [])
    # A recognizer hears a hum or a gasp only by chance, so it cannot reject a take.
    lines = [line for line in script if not set(words(line["text"])) <= reactions()]
    unscored = [line["text"] for line in script if line not in lines]
    judged = transcript
    if unscored:
        unit = dict(unit, dialogue=lines)
        judged = " ".join(w for w in words(transcript) if w not in reactions())
    tokenize = (
        characters
        if any(
            unicodedata.category(c) in ("Lo", "Mn", "Mc")
            for line in lines
            for c in line["text"]
        )
        else words
    )
    if len(list(dialogue_slots(unit))) != len(lines):
        unit = dict(unit, actions=[])
    result, size, matched = comparison(unit, judged, tokenize)
    if not lines:
        failed = not extra and bool(set(words(transcript)) - reactions())
    else:
        missing = [w for c in result["changes"] for w in c["expected"]]
        added = [w for c in result["changes"] for w in c["heard"]]
        insertions = sum(
            max(0, len(c["heard"]) - len(c["expected"])) for c in result["changes"]
        )
        # Recognizers add short words by themselves, but not whole invented ones.
        invented = any(
            len(w) > 3 and w not in reactions()
            for c in result["changes"]
            if c["kind"] == "insert"
            for w in c["heard"]
        )
        # A moved word is not a recognition substitution. Never lose a whole line.
        failed = (
            matched != len(lines)
            or bool(set(missing) & set(added))
            or len(missing) > size // 4
            or (not extra and (invented or insertions > 1))
        )
    return dict(
        result,
        transcript=transcript,
        unscored=unscored,
        needs_review=failed,
        passed=not failed,
        observations=rows,
    )


def listener(config):
    if not config.get("speech_model") or not config.get("python"):
        raise ValueError("Configure speech_model and worker python")
    model = Path(config["speech_model"])
    if model.is_dir():
        model /= "model.safetensors"
    cfg = dict(model=str(model), python=str(config["python"]), device="cpu")
    if config.get("speech_packages"):
        cfg["packages"] = str(config["speech_packages"])
    return model, cfg


def hush(audio, spans, remove, rate=48000):
    """Lay the take's own room tone over removed speech."""
    seconds = len(audio) / rate
    kept = [s for s in spans if s not in remove]
    edges = [(0, 0), *spans, (seconds, seconds)]
    # A pause holds the tail of the last word: loop its quietest piece only.
    size, step = rate // 4, rate // 50
    pieces = [
        audio[i : i + size]
        for a, b in pairwise(edges)
        for i in range(
            round((a[1] + 0.08) * rate), round((b[0] - 0.08) * rate) - size, step
        )
    ]
    if not pieces:
        return None
    tone = min(pieces, key=lambda piece: np.abs(piece).max())
    # Played there and back again, the loop has no seam.
    loop = np.concatenate([tone, tone[::-1]])
    fade = rate // 20
    result = audio.copy()
    for a, b in {
        (
            max([k[1] + 0.08 for k in kept if k[1] <= s[0]], default=0),
            min([k[0] - 0.08 for k in kept if k[0] >= s[1]], default=seconds),
        )
        for s in remove
    }:
        i, j = round(a * rate), min(round(b * rate), len(audio))
        if j <= i:
            continue
        filler = np.resize(loop, (j - i, audio.shape[1]))
        weight = np.ones(j - i, np.float32)
        ramp = np.linspace(0, 1, max(0, min(fade, (j - i) // 2)), dtype=np.float32)
        if i:
            weight[: len(ramp)] = ramp
        if j < len(audio):
            weight[j - i - len(ramp) :] = ramp[::-1]
        weight = weight[:, None]
        result[i:j] = audio[i:j] * (1 - weight) + filler * weight
    return result


def clean(src, unit, config, cache):
    """Remove words nobody wrote from a take. Return None when that is unsafe."""
    lines = unit.get("dialogue", [])
    languages = {line["language"] for line in lines}
    if len(languages) != 1 or unit["duration_seconds"] > 30:
        return None
    model, cfg = listener(config)
    script = " ".join(line["text"] for line in lines)

    def find(folder):
        output = folder / "surplus.json"
        hybrid.worker(
            folder,
            "surplus",
            cfg,
            src,
            output,
            script=script,
            language=next(iter(languages)),
        )
        return output

    stat = model.stat()
    key = [digest(src), script, sorted(languages), cfg, stat.st_mtime_ns, 1]
    found = read(cache.stage("surplus", key, find))
    if not found["remove"]:
        return None

    def cut(folder):
        audio = hush(hybrid.pcm(src), found["spans"], found["remove"])
        if audio is None:
            raise ValueError("No room tone in this take")
        track = folder / "audio.f32"
        audio.astype(np.float32).tofile(track)
        return media.ff(
            folder / "raw.mp4",
            *("-i", Path(src).resolve()),
            *("-f", "f32le", "-ar", 48000, "-ac", 2, "-i", track),
            *("-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy"),
            *("-c:a", "aac", "-b:a", "320k", "-movflags", "+faststart"),
        )

    return cache.stage("cleaned", [digest(src), found, 2], cut), found["remove"]


def inspect(src, unit, config, cache):
    report = dict(
        device="cpu",
        device_reason="WanGP may retain GPU memory between takes",
        failed_prefer=0,
    )
    try:
        model, cfg = listener(config)
        slots = list(windows(unit))

        def make(folder):
            output = folder / "observations.json"
            hybrid.worker(folder, "speech", cfg, src, output, slots=slots, gate=True)
            rows = read(output)
            if not isinstance(rows, list) or len(rows) != len(slots):
                raise ValueError("Incomplete speech observations")
            for row in rows:
                if not isinstance(row["spans"], list) or not isinstance(
                    row["heard"], str
                ):
                    raise ValueError("Invalid speech observation")
                if row["spans"] and not (
                    0 <= row["no_speech"] <= 1 and -float("inf") < row["logprob"] <= 0
                ):
                    raise ValueError("Invalid speech evidence")
            return output

        stat = model.stat()
        key = [digest(src), slots, cfg, stat.st_size, stat.st_mtime_ns, 1]
        result = grade(unit, read(cache.stage("speech", key, make)))
        return dict(
            report, **result, failed_must=int(not result["passed"]), unavailable=None
        )
    except Exception as exc:
        return dict(report, failed_must=0, unavailable=str(exc) or type(exc).__name__)


def audit(run_id, model, language=None):
    if not re.fullmatch("[a-f0-9]{32}", run_id):
        raise ValueError("Invalid run ID")
    root = environment()["runs"] / run_id
    snapshot = read(root / "plan.json")
    state = read(root / "status.json")
    if state["status"] != "completed" or "soundtrack" in snapshot:
        raise ValueError("Requires a completed run without a master soundtrack")
    source = Path(snapshot["source"])
    if digest(source) != snapshot["scenario_sha256"]:
        raise ValueError("Scenario changed since render")
    scenes = read(source)["scenes"]
    if not (model / "tokenizer.json").is_file():
        raise ValueError(
            "Supply a local faster-whisper model directory with tokenizer.json"
        )
    from faster_whisper import WhisperModel

    recognizer = WhisperModel(
        str(model), device="cpu", compute_type="int8", local_files_only=True
    )
    outputs = {s["id"]: s["final"] for s in state.get("scenes", [])}
    reports = []
    for scene in scenes:
        if any(
            "file" in t and "text" not in t
            for t in scene.get("finish", {}).get("dialogue", [])
        ):
            raise ValueError("Supply text for each finished dialogue file")
        if scene.get("finish", {}).get("dialogue"):
            if scene.get("dialogue"):
                raise ValueError("Mixed scripts require action_id and replacement_file")
            scene["dialogue"] = sorted(
                scene["finish"]["dialogue"], key=lambda t: t["start"]
            )
        media = outputs[scene["id"]] if len(scenes) > 1 else state["final"]
        segments, _ = recognizer.transcribe(
            media, language=language, condition_on_previous_text=False
        )
        transcript = " ".join(s.text.strip() for s in segments)
        if "actions" not in scene and not scene.get("dialogue"):
            reports.append(
                dict(
                    scene=scene["id"],
                    script=[],
                    transcript=transcript,
                    changes=[],
                    needs_review=True,
                    reason="unknown_script",
                )
            )
        else:
            reports.append(compare(scene, transcript))
    if not reports:
        raise ValueError("No scenes to review")
    return dict(
        run_id=run_id,
        model=str(model),
        needs_review=any(r["needs_review"] for r in reports),
        reports=reports,
    )
