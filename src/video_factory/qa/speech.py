"""Native take checks and advisory transcription of completed runs."""

import re
import subprocess
import time
import unicodedata
from difflib import SequenceMatcher
from itertools import pairwise
from pathlib import Path

import numpy as np

from video_factory.planner import dialogue_slots
from video_factory.postprocessing import media
from video_factory.qa import hybrid
from video_factory.qa.speech_chain import (
    dialogue_words,
    language_rules,
    normalize,
    once,
    reactions,
    unmatched,
    words,
)
from video_factory.storage import digest, environment, read

SPEECH_VERSION = 4
EXTRA_SECONDS = 0.7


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


def span_extras(unit, rows):
    def tokens(text, language):
        sounds = language_rules(language, "homophones") or {}
        return [sounds.get(w, w) for w in dialogue_words(text, language)]

    script = unit.get("dialogue", [])
    timed = [line for line, _, _ in dialogue_slots(unit)]
    if len(timed) == len(script):
        script = timed
    codes = {
        r["requested_language"]: r["expected_language"]
        for r in rows
        if "requested_language" in r
    }
    expected = []
    for line in script:
        lang = line["language"].strip().lower()
        expected.extend(tokens(line["text"], codes.get(lang, lang)))
    parts = []
    spans = []
    for row in rows:
        for (start, end), text in zip(row["spans"], row["alone"], strict=True):
            part = once(words(text))
            parts.append("".join(tokens(" ".join(part), row.get("language", ""))))
            spans.append([start, end, " ".join(part)])
    skipped, complete, edges = unmatched(expected, parts)
    glued = [[*spans[i][:2], parts[i][a:b]] for i, a, b in edges]
    return [spans[i] for i in skipped], complete, glued


def duration(spans):
    return round(sum(end - start for start, end, *_ in spans), 6)


def grade(unit, rows):
    sounds = reactions()
    extra = unit["speech_check"] == "allow_extra"
    surplus, complete, glued = [], True, []
    if not extra and all("alone" in row for row in rows):
        surplus, complete, glued = span_extras(unit, rows)
    heard = []
    for row in rows:
        if row["spans"] and row["no_speech"] < 0.45 and row["logprob"] > -1:
            heard.append(row["heard"])
    transcript = " ".join(heard).strip()
    script = unit.get("dialogue", [])
    # A recognizer hears a hum or a gasp only by chance, so it cannot reject a take.
    lines = [line for line in script if not set(words(line["text"])) <= sounds]
    unscored = [line["text"] for line in script if line not in lines]
    judged = transcript
    if unscored:
        unit = dict(unit, dialogue=lines)
        judged = " ".join(w for w in words(transcript) if w not in sounds)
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
        failed = not extra and bool(set(words(transcript)) - sounds)
    else:
        missing = [w for c in result["changes"] for w in c["expected"]]
        added = [w for c in result["changes"] for w in c["heard"]]
        insertions = sum(
            max(0, len(c["heard"]) - len(c["expected"])) for c in result["changes"]
        )
        # Recognizers add short words by themselves, but not whole invented ones.
        invented = any(
            len(w) > 3 and w not in sounds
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
    if glued:
        result["glued"] = glued
    if not complete:
        result["span_complete"] = False
    if surplus:
        heard_extra = [w for _, _, text in surplus for w in tokenize(text)]
        if duration(surplus) >= EXTRA_SECONDS:
            result["transcript_exact"] = not result["changes"]
            result["extra"] = surplus
            result["changes"].append(
                dict(
                    kind="insert",
                    expected=[],
                    heard=heard_extra,
                    lines=[],
                    extra=surplus,
                )
            )
            failed = True
        else:
            result["notes"] = surplus
            if (
                not script
                or all(c["kind"] == "insert" for c in result["changes"])
                and [w for c in result["changes"] for w in c["heard"]] == heard_extra
            ):
                failed = False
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
    cfg = dict(model=str(model), python=str(config["python"]))
    if config.get("speech_packages"):
        cfg["packages"] = str(config["speech_packages"])
    return model, cfg


def free_mib():
    raw = subprocess.check_output(
        ["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
        text=True,
        stderr=subprocess.DEVNULL,
        timeout=3,
    )
    # CUDA ordinals can be remapped. Never budget from a larger neighbour.
    return min(int(line) for line in raw.splitlines())


def choose_device(model, config):
    # Local Whisper checkpoints may store half precision weights.
    size = (2 * model.stat().st_size + 1048575) // 1048576
    needed = size + config.get("speech_reserve_mib", 4096)
    try:
        free = free_mib()
    except (OSError, subprocess.SubprocessError, ValueError):
        return "cpu", "GPU memory unknown"
    return ("cuda" if free >= needed else "cpu"), f"{free} MiB free, need {needed}"


def validate(result, spec):
    if "script" in spec:
        if not isinstance(result["remove"], list) or not isinstance(
            result["spans"], list
        ):
            raise ValueError("Invalid speech removal")
        return
    if not isinstance(result, list) or len(result) != len(spec["slots"]):
        raise ValueError("Incomplete speech observations")
    for row in result:
        if not isinstance(row["spans"], list) or not isinstance(row["heard"], str):
            raise ValueError("Invalid speech observation")
        if "alone" in row and (
            len(row["alone"]) != len(row["spans"])
            or not all(isinstance(text, str) for text in row["alone"])
        ):
            raise ValueError("Incomplete span readings")
        if row["spans"] and not (
            0 <= row["no_speech"] <= 1 and -float("inf") < row["logprob"] <= 0
        ):
            raise ValueError("Invalid speech evidence")


def checked(cache, name, key, src, config, cfg, report, **spec):
    """Probe only on cache misses. Each blocking launch owns its CUDA context."""
    start = time.monotonic()
    report.update(device="cache", device_reason="cached observations")

    def make(folder):
        device, reason = choose_device(Path(cfg["model"]), config)
        report.update(device=device, device_reason=reason)

        def run(target):
            work = folder if target == device else folder / "fallback"
            work.mkdir(exist_ok=True)
            output = work / "observations.json"
            options = dict(spec)
            if "script" in spec or spec.get("gate"):
                options["batch_size"] = (
                    config.get("speech_batch_size", 4) if target == "cuda" else 1
                )
            hybrid.worker(work, name, dict(cfg, device=target), src, output, **options)
            validate(read(output), spec)
            return output

        try:
            return run(device)
        except Exception as exc:
            if device == "cpu":
                raise
            report.update(device="cpu", device_reason=f"CUDA failed: {exc}")
            return run("cpu")

    try:
        return read(cache.stage(name, key, make))
    finally:
        report["seconds"] = round(time.monotonic() - start, 3)


def stillness(audio, rate):
    """Make room tone out of the quietest moments when a take never pauses."""
    size = rate // 50
    count = len(audio) // size
    if count < 5:
        return None
    frames = audio[: count * size].reshape(count, size, -1)
    level = np.sqrt((frames**2).mean(axis=(1, 2)))
    calm = np.argsort(level)[:5]
    shape = np.abs(np.fft.rfft(frames[calm], axis=1)).mean(axis=0)
    length = rate
    bins = np.fft.rfftfreq(length) * size
    noise = np.random.default_rng(0)
    tone = np.empty((length, audio.shape[1]), np.float32)
    for channel in range(audio.shape[1]):
        bands = np.interp(bins, np.arange(len(shape)), shape[:, channel])
        phase = np.exp(2j * np.pi * noise.random(len(bands)))
        tone[:, channel] = np.fft.irfft(bands * phase, length)
    # Between two words the voice still rings: stay well below a whisper.
    # A take may open with digital zero, and a real room is never that silent.
    wanted = min(max(float(level[calm].mean()), 0.0007), 0.003)
    return tone * (wanted / max(float(tone.std()), 1e-9))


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
    if pieces:
        tone = min(pieces, key=lambda piece: np.abs(piece).max())
    else:
        tone = stillness(audio, rate)
        if tone is None:
            return None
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


def isolate(src, unit, config, cache, report):
    """Search for a cut when the whole transcript itself contains insertions."""
    lines = unit.get("dialogue", [])
    languages = {line["language"] for line in lines}
    if len(languages) != 1 or unit["duration_seconds"] > 30:
        return None
    model, cfg = listener(config)
    script = " ".join(line["text"] for line in lines)

    checksum = digest(src)
    key = [
        checksum,
        script,
        sorted(languages),
        dict(cfg, device="cpu"),
        model.stat().st_mtime_ns,
        SPEECH_VERSION,
    ]
    return checked(
        cache,
        "surplus",
        key,
        src,
        config,
        cfg,
        report if report is not None else {},
        script=script,
        language=next(iter(languages)),
    )


def exact(report):
    return not (
        report["unavailable"]
        or report["failed_must"]
        or report.get("changes")
        or report.get("extra")
    )


def clean(src, unit, config, cache, report=None, *, evidence=None):
    """Use only whole VAD spans and check the actual encoded result."""
    evidence = evidence or inspect(src, unit, config, cache)
    if (
        evidence.get("unavailable")
        or not evidence.get("failed_must")
        or unit.get("speech_check") == "allow_extra"
        or (
            not evidence.get("span_complete", True)
            and not (evidence.get("extra") and evidence.get("transcript_exact"))
        )
        or any(c["kind"] != "insert" for c in evidence["changes"])
    ):
        return None
    if evidence.get("extra"):
        found = dict(
            spans=[span for row in evidence["observations"] for span in row["spans"]],
            remove=[[a, b] for a, b, _ in evidence["extra"]],
        )
        if report is not None:
            report.update(
                device="cache", seconds=0, device_reason="using span readings"
            )
    else:
        found = isolate(src, unit, config, cache, report)
    if not found or not found["remove"]:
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

    path = cache.stage("cleaned", [digest(src), found, 2], cut)
    verified = inspect(path, unit, config, cache)
    if report is not None:
        report["verification"] = verified
    if not exact(verified):
        return None
    return path, found["remove"]


def inspect(src, unit, config, cache):
    report = dict(failed_prefer=0, device=None, seconds=0)
    try:
        model, cfg = listener(config)
        slots = list(windows(unit))
        stat = model.stat()
        allow_extra = unit["speech_check"] == "allow_extra"
        key = [
            digest(src),
            slots,
            dict(cfg, device="cpu"),
            stat.st_size,
            stat.st_mtime_ns,
            SPEECH_VERSION,
            allow_extra,
        ]
        rows = checked(
            cache,
            "speech",
            key,
            src,
            config,
            cfg,
            report,
            slots=slots,
            gate=True,
            allow_extra=allow_extra,
        )
        result = grade(unit, rows)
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
