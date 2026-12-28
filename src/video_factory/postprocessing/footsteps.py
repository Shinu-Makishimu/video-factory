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


def relocate(audio, rate, hits, targets):
    """Replace impact windows only. Preserve other sounds between them."""
    lead = round(rate * 0.02)
    gaps = [b - a for seq in (hits, targets) for a, b in zip(seq, seq[1:])]
    tail = min(round(rate * 0.24), min(gaps, default=rate) - lead)
    size = lead + tail
    points = hits + targets
    if min(points) < lead or max(points) + tail > len(audio):
        return None
    if tail < 2 * lead:
        return None
    windows = [audio[i - lead : i + tail] for i in hits]
    pieces = (audio[i : i + size] for i in range(0, len(audio) - size + 1, lead))
    tone = min(pieces, key=lambda x: np.max(np.abs(x)))
    if np.mean(tone**2) * 4 >= np.median([np.mean(w**2) for w in windows]):
        return None
    result = audio.copy()
    for i in hits:
        blend(result[i - lead : i + tail], tone, lead)
    strongest = max(windows, key=lambda w: np.max(np.abs(w)))
    if len(windows) > len(targets):
        windows = [
            windows[round(i)] for i in np.linspace(0, len(windows) - 1, len(targets))
        ]
    for n, i in enumerate(targets):
        sound = windows[n] if n < len(windows) else strongest
        blend(result[i - lead : i + tail], sound, lead)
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
    # A short confident run cannot explain impacts throughout a longer action.
    span = 1.25 * np.median(np.diff(contacts)) if len(contacts) > 1 else 0
    if any(min(abs(o - c) for c in contacts) > span for o in onsets):
        return audio, dict(report, status="unsafe_edit")
    targets = [round(c * rate / fps) - start for c in contacts]
    edited = relocate(audio, rate, hits, targets)
    if edited is not None:
        after = frames(impacts(edited, rate))
        delta = offsets(contacts, after)
        if len(after) == len(contacts) and all(abs(x) <= 2 for x in delta):
            return edited, dict(
                report, status="adjusted", onsets_after=after, offsets_after=delta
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
        contacts = gait.contacts(src, round(start * fps), round(end * fps), fps)
        audio[first:last], report = align(audio[first:last], rate, fps, first, contacts)
        reports.append(dict(id=slot["id"], **report))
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
        [digest(src), digest(native), slots, 1],
        lambda folder: process(folder, src, native, slots, fps, stream),
    )
    return (native if result.suffix == ".json" else result), read(
        result.parent / "steps.json"
    )
