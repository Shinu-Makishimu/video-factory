"""Record native dialogue once and retain it across picture retakes."""

import time
import wave
from math import gcd
from pathlib import Path

import numpy as np

from video_factory import assembly
from video_factory.providers.h3 import AUDIO_GUIDES, check_resolved
from video_factory.qa import hybrid, speech
from video_factory.storage import digest, environment, read, write

RATE = 48000


def resolution(size):
    width, height = map(int, size.split("x"))
    # Prefer the exact aspect on the provider's 16-pixel grid.
    divisor = gcd(width, height)
    step = max(width, height) // divisor * 16
    multiple = max(1, round(256 / step))
    if step * multiple <= min(384, max(width, height)):
        w, h = (n // divisor * 16 * multiple for n in (width, height))
        if min(w, h) >= 32:
            return f"{w}x{h}"
    scale = min(1, 256 / max(width, height))
    return "x".join(str(max(32, round(n * scale / 16) * 16)) for n in (width, height))


def record(provider, request, folder):
    """Keep provider failures outside the recoverable speech check."""
    folder.mkdir(parents=True, exist_ok=True)
    receipt = folder / "draft.json"
    if receipt.exists():
        saved = read(receipt)
        if digest(saved["path"]) != saved["sha256"]:
            raise ValueError("Changed draft master")
        return Path(saved["path"])
    if not request.get("opening"):
        check_resolved(request, request["settings"])
    raw = provider.generate(request, folder)
    write(receipt, dict(path=str(raw), sha256=digest(raw)))
    return raw


def listen(raw, request, unit, cache, row):
    assembly.validate_master(raw, request)
    source = raw
    if "keep_frames" in request:
        source = cache.stage(
            "draft_trim",
            [raw, request],
            lambda tmp: assembly.join(tmp, [raw], [request]),
        )
    config = environment()
    report = row["speech"] = speech.inspect(source, unit, config, cache)
    if report["unavailable"]:
        return None
    if report["failed_must"]:
        if any(c["kind"] != "insert" for c in report.get("changes", [])):
            return None
        report["isolate"] = {}
        found = speech.clean(source, unit, config, cache, report["isolate"])
        if not found:
            return None
        source, removed = found
        report = row["cleaned"] = speech.inspect(source, unit, config, cache)
        if report["unavailable"] or report["failed_must"]:
            return None
        report["removed"] = removed

    guide = cache.stage(
        "guide",
        [raw, source, request.get("previous_frame"), unit["duration_seconds"]],
        lambda folder: extract(
            folder, raw, source if "removed" in report else None, request
        ),
    )
    return dict(guide=str(guide), sha256=digest(guide), speech=report)


def extract(folder, raw, cleaned_source, request):
    # H3 needs the repeated opening frame and the tail beyond the cut.
    audio = hybrid.pcm(raw)
    length = request["settings"]["video_length"] * (RATE // 24)
    if abs(len(audio) - length) > RATE * 0.04:
        raise ValueError("Draft soundtrack duration mismatch")
    if cleaned_source:
        start = int(request.get("previous_frame", False)) * (RATE // 24)
        cleaned = hybrid.pcm(cleaned_source)
        frames = request.get("keep_frames", request["settings"]["video_length"])
        if abs(len(cleaned) - frames * (RATE // 24)) > RATE * 0.04:
            raise ValueError("Cleaned soundtrack duration mismatch")
        count = min(len(audio) - start, len(cleaned), frames * (RATE // 24))
        audio[start : start + count] = cleaned[:count]
    path = folder / "guide.wav"
    with wave.open(str(path), "wb") as stream:
        stream.setparams((2, 2, RATE, 0, "NONE", ""))
        stream.writeframes(
            np.clip(audio * 32768, -32768, 32767).astype("<i2").tobytes()
        )
    return path


def choose(provider, request, unit, cache, folder):
    receipt = folder / "selection.json"
    if receipt.exists():
        result = read(receipt)
        if not result["fallback"] and digest(result["guide"]) != result["sha256"]:
            raise ValueError("Changed kept soundtrack")
        return result
    options = request["sound_first"]
    settings = request["settings"]
    size = resolution(settings["resolution"])
    rows = []
    result = dict(attempts=rows, seconds=0, seed=None, fallback=True)
    for i in range(options["limit"]):
        seed = (options["seed"] + 104729 * i) % 2147483647 if i else options["seed"]
        draft = dict(request, settings=dict(settings, resolution=size, seed=seed))
        work = folder / str(i)
        saved = work / "check.json"
        if saved.exists():
            row = read(saved)
        else:
            start = time.monotonic()
            raw = record(provider, draft, work)
            row = dict(seed=seed, resolution=size)
            try:
                row["choice"] = listen(raw, draft, unit, cache, row)
            except Exception as exc:
                row["error"] = str(exc)
            row["seconds"] = round(time.monotonic() - start, 3)
            write(saved, row)
        choice = row.pop("choice", None)
        rows.append(row)
        result["seconds"] = round(result["seconds"] + row["seconds"], 3)
        if choice:
            result.update(choice, seed=seed, fallback=False)
            break
        if row.get("speech", {}).get("unavailable"):
            break
    if result["fallback"]:
        result["note"] = "No draft passed speech checks. Filming with native dialogue."
    write(receipt, result)
    return result


def bind(request, result):
    if result["fallback"]:
        return request
    settings = dict(request["settings"])
    for key in AUDIO_GUIDES:
        settings.pop(key, None)
    settings.update(
        audio_prompt_type="AS",
        audio_guide=result["guide"],
        prompt=request["sound_first"]["prompt"],
    )
    return dict(
        request,
        settings=settings,
        kept_sha256=result["sha256"],
        audio_sha256={"audio_guide": result["sha256"]},
    )


def compare(expected, actual):
    """Measure zero-lag similarity and estimate delay from the correlation peak."""
    count = min(len(expected), len(actual))
    if count < 6:
        raise ValueError("Empty soundtrack")
    a, b = (x[:count].astype(float) for x in (expected, actual))
    energy_a, energy_b = np.sum(a * a), np.sum(b * b)
    power = np.sqrt(energy_a * energy_b)
    level_ok = bool(0.9 * energy_a <= energy_b <= 1.1 * energy_a)
    similarity = float(np.sum(a * b) / power) if power else float(np.array_equal(a, b))

    # Average six samples per channel for an 8 kHz delay estimate.
    def spectrum(x):
        blocks = x[: count // 6 * 6].reshape(-1, 6, 2).mean(axis=1)
        return np.fft.rfft(blocks, n=size, axis=0)

    size = 1 << (2 * (count // 6)).bit_length()
    cross = (spectrum(b) * spectrum(a).conj()).sum(axis=1)
    lag = int(np.argmax(np.fft.irfft(cross, n=size)))
    lag = (lag if lag <= size // 2 else lag - size) / 8000
    delta = (len(actual) - len(expected)) / RATE
    return dict(
        duration_delta=delta,
        correlation=similarity,
        lag=lag,
        level_ok=level_ok,
        passed=level_ok
        and abs(delta) <= 0.04
        and similarity >= 0.98
        and abs(lag) <= 0.01,
    )


def verify(master, request, result):
    try:
        if digest(result["guide"]) != result["sha256"]:
            raise ValueError("Changed kept soundtrack")
        audio = hybrid.pcm(result["guide"])
        if "keep_frames" in request:
            start = int(request["previous_frame"]) * (RATE // 24)
            audio = audio[start : start + request["keep_frames"] * (RATE // 24)]
        match = compare(audio, hybrid.pcm(master))
    except Exception as exc:
        match = dict(passed=False, error=str(exc))
    if match["passed"]:
        return dict(result["speech"], soundtrack=match)
    return dict(
        passed=False,
        failed_must=1,
        failed_prefer=0,
        unavailable=None,
        needs_review=True,
        soundtrack=match,
    )
