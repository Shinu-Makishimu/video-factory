"""Record native dialogue once and retain it across picture retakes."""

import time
import wave
from pathlib import Path

import numpy as np

from video_factory import assembly
from video_factory.providers.h3 import AUDIO_GUIDES, check_resolved
from video_factory.qa import hybrid, speech
from video_factory.storage import digest, environment, read, write

VERSION = 3
RATE = 48000
# The model ends its sound on a whole audio block, a little after the last picture.
TAIL = 0.2


def resolution(size):
    # The provider rounds each side to 32 pixels: ask for what it will return.
    width, height = map(int, size.split("x"))
    scale = min(1, 256 / max(width, height))
    return "x".join(str(max(32, round(n * scale / 32) * 32)) for n in (width, height))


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
    reason = "Passed without editing"
    extra = speech.duration(report.get("extra", []))
    removed = []
    if report["failed_must"]:
        changes = report.get("changes", [])
        if any(c["kind"] != "insert" for c in changes):
            return None
        report["isolate"] = {}
        try:
            found = speech.clean(
                source, unit, config, cache, report["isolate"], evidence=report
            )
        except Exception as exc:
            row["clean_error"] = str(exc)
            found = None
        if found:
            cleaned, cuts = found
            check = report["isolate"].pop("verification", None)
            if check is None:
                check = speech.inspect(cleaned, unit, config, cache)
            row["cleaned"] = check
            if speech.exact(check):
                source, removed, report = cleaned, cuts, check
                report["removed"] = removed
                reason = "Least speech removed"
        if not removed:
            if not extra or not report.get("transcript_exact"):
                return None
            reason = "Correct transcript with the shortest remaining extra voice"

    if report.get("glued") and not report.get("extra"):
        reason = "Possible extra speech attached to a line"
    guide = cache.stage(
        "guide",
        [raw, source, request.get("previous_frame"), unit["duration_seconds"]],
        lambda folder: extract(
            folder, raw, source if "removed" in report else None, request
        ),
    )
    return dict(
        guide=str(guide),
        sha256=digest(guide),
        speech=report,
        note=reason,
        extra=extra or speech.duration(removed),
        removed_seconds=speech.duration(removed),
    )


def extract(folder, raw, cleaned_source, request):
    # H3 needs the repeated opening frame and the tail beyond the cut.
    audio = hybrid.pcm(raw)
    length = request["settings"]["video_length"] * (RATE // 24)
    if not -0.04 <= (len(audio) - length) / RATE <= TAIL:
        raise ValueError("Draft soundtrack duration mismatch")
    audio = audio[:length].copy()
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


def rank(choice):
    if choice["extra"] and not choice["removed_seconds"]:
        return 3, choice["extra"]
    if glued := choice["speech"].get("glued"):
        return 2, speech.duration({(a, b) for a, b, _ in glued})
    if choice["removed_seconds"]:
        return 1, choice["removed_seconds"]
    return 0, 0


def choose(provider, request, unit, cache, folder):
    receipt = folder / "selection.json"
    if receipt.exists() and (result := read(receipt)).get("version") == VERSION:
        if not result["fallback"] and digest(result["guide"]) != result["sha256"]:
            raise ValueError("Changed kept soundtrack")
        return result
    options = request["sound_first"]
    settings = request["settings"]
    size = resolution(settings["resolution"])
    rows = []
    result = dict(
        version=VERSION, attempts=rows, seconds=0, seed=None, fallback=True, extra=None
    )
    for i in range(options["limit"]):
        seed = (options["seed"] + 104729 * i) % 2147483647 if i else options["seed"]
        draft = dict(request, settings=dict(settings, resolution=size, seed=seed))
        work = folder / str(i)
        saved = work / "check.json"
        row = read(saved) if saved.exists() else {}
        if row.get("version") != VERSION:
            start = time.monotonic()
            raw = record(provider, draft, work)
            row = dict(version=VERSION, seed=seed, resolution=size)
            try:
                row["choice"] = listen(raw, draft, unit, cache, row)
            except Exception as exc:
                row["error"] = str(exc)
            row["seconds"] = round(time.monotonic() - start, 3)
            write(saved, row)
        choice = row.pop("choice", None)
        rows.append(row)
        result["seconds"] = round(result["seconds"] + row["seconds"], 3)
        if choice and (result["fallback"] or rank(choice) < rank(result)):
            result.update(choice, seed=seed, fallback=False)
            if rank(choice)[0] == 0:
                break
        if row.get("speech", {}).get("unavailable"):
            break
        # A fault that repeats word for word does not depend on the seed.
        if row.get("error") and [r.get("error") for r in rows[-2:-1]] == [row["error"]]:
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
        and -0.04 <= delta <= TAIL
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
