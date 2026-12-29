"""Align isolated native impacts before the scene mix."""

import subprocess

import numpy as np

from video_factory.storage import digest, read, write

from . import gait


def impacts(audio, rate):
    """Find short attacks that rise above, then return towards local ambience."""
    hop = round(rate * 0.01)
    blocks = audio[: len(audio) // hop * hop].reshape(-1, hop, audio.shape[1])
    power = np.mean(blocks**2, axis=(1, 2))
    db = 10 * np.log10(power + 1e-12)
    peaks = []
    for i in range(3, len(db) - 5):
        if db[i] < -60 or db[i] < max(db[max(0, i - 8) : i + 9]):
            continue
        floor = np.median(db[max(0, i - 14) : i - 1])
        if db[i] - floor < 10 or db[i] - np.median(db[i + 5 : i + 17]) < 6:
            continue
        if peaks and i * hop - peaks[-1] < 0.18 * rate:
            continue
        first = i
        while first > i - 6 and first > 0 and db[first - 1] > floor + 5:
            first -= 1
        peaks.append(first * hop)
    return peaks


def blend(target, source, fade):
    ramp = np.linspace(0, 1, fade, dtype=np.float32)[:, None]
    target[:fade] += (source[:fade] - target[:fade]) * ramp
    target[fade:-fade] = source[fade:-fade]
    target[-fade:] += (source[-fade:] - target[-fade:]) * ramp[::-1]


def walking_ranges(targets, rate):
    """Keep pauses between distinct runs out of the edit."""
    period = np.median(np.diff(targets))
    cuts = np.flatnonzero(np.diff(targets) > 1.5 * period) + 1
    for run in np.split(targets, cuts):
        yield run[0] - round(period / 2), run[-1] + round(rate * 0.24)


def palette(audio, hits, lead, tail):
    """Rank isolated attacks above their tails, excluding the next attack."""
    sounds = []
    for hit, following in zip(hits, [*hits[1:], len(audio)]):
        end = min(hit + tail, following - lead)
        if hit < lead or end - hit < 4 * lead:
            continue
        sound = audio[hit - lead : end]
        power = np.mean(sound[lead : 4 * lead] ** 2)
        decay = np.mean(sound[-lead:] ** 2)
        if power > 2 * decay:
            sounds.append((power / np.sqrt(decay + 1e-12), power, sound))
    return sorted(sounds, key=lambda item: item[0], reverse=True)[:5]


def quiet_tone(audio, size, lead, hits):
    """Avoid sampling even a faint detected attack as room tone."""
    for length in (size, 5 * lead):
        pieces = (
            audio[i : i + length]
            for i in range(0, len(audio) - length + 1, lead)
            if not any(i - length < hit < i + length for hit in hits)
        )
        tone = min(pieces, key=lambda x: np.max(np.abs(x)), default=None)
        if tone is not None:
            return np.pad(tone, ((0, size - length), (0, 0)), mode="reflect")


def erase(result, ranges, hits, tone, lead):
    """Clip fades to the run boundaries, including at a pause."""
    for lo, hi in ranges:
        for i in hits:
            if lo <= i < hi:
                begin = max(0, lo, i - lead)
                end = min(len(result), hi, i - lead + len(tone))
                if end - begin < 2 * lead:
                    return False
                blend(result[begin:end], tone[: end - begin], lead)
    return True


def relocate(audio, rate, hits, targets, protected=()):
    """Erase old attacks before placing a varied set of clean native sounds."""
    lead = round(rate * 0.02)
    tail = min(round(rate * 0.24), min(np.diff(targets)) - lead)
    size = lead + tail
    if min(targets) < lead or max(targets) + tail > len(audio):
        return None
    if tail < 4 * lead:
        return None
    sounds = palette(audio, hits, lead, tail)
    if not sounds:
        return None
    tone = quiet_tone(audio, size, lead, [*hits, *protected])
    if tone is None:
        return None
    floor = np.mean(tone**2)
    sounds = [item for item in sounds if item[1] > 4 * floor]
    if not sounds:
        return None

    result = audio.copy()
    if not erase(result, walking_ranges(targets, rate), hits, tone, lead):
        return None

    # Follow gradual changes in loudness without repeating the same attack level.
    levels = [np.mean(audio[i : i + 3 * lead] ** 2) for i in hits]
    envelope = [np.median(levels[max(0, i - 1) : i + 2]) for i in range(len(hits))]
    rng = np.random.default_rng(0)
    for n, i in enumerate(targets):
        _, power, sound = sounds[n % len(sounds)]
        background = np.mean(result[max(0, i - 7 * lead) : i] ** 2)
        level = max(np.interp(i, hits, envelope), 20 * background)
        gain = min(1.0, np.sqrt(level / power)) * rng.uniform(0.85, 1.0)
        attack = np.zeros_like(sound)
        blend(attack, sound * gain, lead)
        result[i - lead : i - lead + len(sound)] += attack
    if np.max(np.abs(result)) > max(1, np.max(np.abs(audio))):
        return None
    return result


def offsets(contacts, onsets):
    """Match nearest pairs once, leaving missing impacts explicit."""
    result = [None] * len(contacts)
    used = set()
    for _, i, j in sorted(
        (abs(c - o), i, j) for i, c in enumerate(contacts) for j, o in enumerate(onsets)
    ):
        if result[i] is None and j not in used:
            result[i] = onsets[j] - contacts[i]
            used.add(j)
    return result


def align(audio, rate, fps, start, contacts):
    """Return a checked edit or the original samples and the reason for abstaining."""

    def frames(samples):
        return [round((start + i) * fps / rate) for i in samples]

    hits = impacts(audio, rate)
    onsets = frames(hits)
    before = offsets(contacts, onsets)
    report = dict(
        contacts=contacts,
        onsets=onsets,
        offsets_before=before,
        onsets_after=onsets,
        offsets_after=before,
    )
    if not contacts:
        return audio, dict(report, status="uncertain_contacts")
    if not hits:
        return audio, dict(report, status="no_impacts")
    if len(hits) == len(contacts) and all(abs(x) <= 2 for x in before):
        return audio, dict(report, status="aligned")
    if len(contacts) < 3:
        return audio, dict(report, status="unsafe_edit")
    targets = [round(c * rate / fps) - start for c in contacts]
    ranges = list(walking_ranges(targets, rate))

    def walking(i):
        return any(lo <= i < hi for lo, hi in ranges)

    steps = [i for i in hits if walking(i)]
    protected = [i for i in hits if not walking(i)]
    before = offsets(contacts, frames(steps))
    report.update(offsets_before=before, offsets_after=before)
    if not steps or (len(steps) == len(contacts) and all(abs(x) <= 2 for x in before)):
        return audio, dict(report, status="unsafe_edit")
    # Never let a fade or a tail overlap an unrelated attack.
    if any(abs(i - j) < 0.26 * rate for i in protected for j in steps + targets):
        return audio, dict(report, status="unsafe_edit")
    edited = relocate(audio, rate, steps, targets, protected)
    if edited is not None:
        checked = impacts(edited, rate)
        after = frames([i for i in checked if walking(i)])
        delta = offsets(contacts, after)
        outside = [i for i in checked if not walking(i)]
        if (
            outside == protected
            and len(after) == len(contacts)
            and all(abs(x) <= 2 for x in delta)
        ):
            return edited, dict(
                report,
                status="adjusted",
                onsets_after=frames(checked),
                offsets_after=delta,
            )
    return audio, dict(report, status="unsafe_edit")


def decode(native, channels):
    raw = subprocess.check_output(
        [
            "ffmpeg",
            "-v",
            "error",
            *("-threads", "1", "-i", str(native), "-map", "0:a:0"),
            *("-threads", "1", "-f", "f32le", "-"),
        ]
    )
    return np.frombuffer(raw, "<f4").reshape(-1, channels).copy()


def process(folder, src, native, slots, fps, stream):
    rate = int(stream["sample_rate"])
    channels = stream["channels"]
    audio = decode(native, channels)
    reports = []
    for slot in slots:
        start, end = slot["start"], slot["end"]
        if slot["dialogue"]:
            reports.append(dict(id=slot["id"], status="dialogue"))
            continue
        first, last = round(start * rate), round(end * rate)
        contacts, inferred = gait.detect(src, round(start * fps), round(end * fps), fps)
        audio[first:last], report = align(audio[first:last], rate, fps, first, contacts)
        reports.append(dict(id=slot["id"], interpolated=inferred, **report))
    receipt = folder / "steps.json"
    write(receipt, reports)
    if not any(r["status"] == "adjusted" for r in reports):
        return receipt
    wav = folder / "native.wav"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            *("-f", "f32le", "-ar", str(rate), "-ac", str(channels), "-i", "-"),
            *("-threads", "1", "-c:a", "pcm_f32le", str(wav)),
        ],
        input=audio.tobytes(),
        check=True,
    )
    return wav


def sync(stage, src, native, slots, fps, stream, lines):
    """Protect replacement dialogue too, including edits added after planning."""
    slots = [
        dict(
            s,
            dialogue=s["dialogue"]
            or any(t["start"] < s["end"] and t["end"] > s["start"] for t in lines),
        )
        for s in slots
    ]
    result = stage(
        "steps",
        [digest(src), digest(native), slots, 2],
        lambda folder: process(folder, src, native, slots, fps, stream),
    )
    return (native if result.suffix == ".json" else result), read(
        result.parent / "steps.json"
    )
