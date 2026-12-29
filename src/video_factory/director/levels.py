"""Balance the sound of separate takes against the speech of the whole film.

Every take brings its own background: one hums loudly, the next is digitally silent
between the words. Joined, they jump. Levels are measured in short windows, so a
scripted bang stays loud and only the steady background moves.
"""

import subprocess
import wave

import numpy as np

from video_factory.postprocessing import media

from .document import FPS, RATE

WINDOW = RATE // 20
# Decibels below the speech of the film.
LOUD = 20
MUTE = 26
DEAD = 44
TONE = 38
DEEPEST_CUT = 10
RAMP = 0.4
# Seconds of a beat before its low level can pass for a background.
STEADY = 2
# Peaks of generated sounds. A sound nobody described stays in the background.
DESCRIBED = -9
GUESSED = -15


def segments(shots, units):
    """Place every beat on the film's clock."""
    result = []
    for shot, unit in zip(shots, units, strict=True):
        frame = unit.get("start_frame", 0)
        for number, beat in enumerate(shot["beats"], 1):
            end = frame + beat["frames"]
            result.append(
                dict(
                    shot=shot["id"],
                    number=number,
                    beat=beat,
                    start=frame / FPS,
                    end=end / FPS,
                )
            )
            frame = end
    return result


def samples(film):
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(film), "-map", "0:a:0", "-ac", "2"]
        + ["-ar", str(RATE), "-f", "f32le", "-"],
        stdout=subprocess.PIPE,
        check=True,
    ).stdout
    return np.frombuffer(raw, np.float32).reshape(-1, 2)


def loudness(sound):
    """RMS of 50 ms windows in decibels."""
    count = len(sound) // WINDOW
    power = np.square(sound[: count * WINDOW], dtype=np.float64)
    return 10 * np.log10(power.reshape(count, -1).mean(axis=1) + 1e-12)


def measure(sound, parts):
    """Compare the background and the peaks of each beat with the speech."""
    rows = loudness(sound)
    result = []
    for part in parts:
        a, b = (round(part[k] * RATE / WINDOW) for k in ("start", "end"))
        cut = rows[a : max(b, a + 1)]
        if not len(cut):
            continue
        quiet, loud = np.percentile(cut, (20, 90))
        result.append(dict(part, background=float(quiet), loud=float(loud)))
    spoken = [r["loud"] for r in result if r["beat"].get("say")]
    return result, float(np.median(spoken)) if spoken else None


def curves(rows, speech, count):
    """Gain for loud beats without words and room tone for dead ones, per sample."""
    gain = np.zeros(len(rows))
    tone = np.zeros(len(rows))
    for i, row in enumerate(rows):
        excess = row["background"] - (speech - LOUD)
        # Turning a spoken beat down would take the words with it, and a short one
        # may be nothing but its own event.
        steady = row["end"] - row["start"] >= STEADY
        if excess > 0 and steady and not row["beat"].get("say"):
            gain[i] = -min(excess, DEEPEST_CUT)
        if row["background"] < speech - DEAD:
            tone[i] = 1
    points = []
    for i, row in enumerate(rows):
        width = min(RAMP, (row["end"] - row["start"]) / 2)
        # Cuts between shots may jump, inside a take the background glides. The
        # glide lies in the beat without words, a line may start a little early.
        first = i == 0 or rows[i - 1]["shot"] != row["shot"]
        last = i + 1 == len(rows) or rows[i + 1]["shot"] != row["shot"]
        before = 0 if first or row["beat"].get("say") else width
        after = 0 if last or row["beat"].get("say") else width
        points += [(row["start"] + before, i), (row["end"] - after - 1e-4, i)]
    clock = np.arange(count) / RATE
    times = [t for t, _ in points]
    return [
        np.interp(clock, times, [values[i] for _, i in points])
        for values in (gain, tone)
    ]


def room(count, level, seed):
    """Soft low noise without a pitch, the sound of a place where nothing happens."""
    noise = np.random.default_rng(seed).standard_normal((count, 2))
    spectrum = np.fft.rfft(noise, axis=0)
    hertz = np.fft.rfftfreq(count, 1 / RATE)
    shape = (hertz / 60) ** 2 / (1 + (hertz / 60) ** 2) / (1 + (hertz / 500) ** 2)
    noise = np.fft.irfft(spectrum * shape[:, None], count, axis=0)
    return noise * 10 ** (level / 20) / np.sqrt(np.mean(noise**2))


def balance(film, parts, folder, seed=0):
    """Return a film with an even background and what was changed in it."""
    if not media.info(film)[4]:
        return film, []
    sound = samples(film)
    rows, speech = measure(sound, parts)
    if speech is None:
        return film, []
    gain, tone = curves(rows, speech, len(sound))
    report = []
    for row in rows:
        middle = min(len(sound) - 1, round((row["start"] + row["end"]) / 2 * RATE))
        change = {}
        if gain[middle] < -0.5:
            change["background_db"] = round(float(gain[middle]), 1)
        if tone[middle] > 0.5:
            change["room_tone"] = True
        if change:
            report.append(dict(shot=row["shot"], beat=row["number"], **change))
    if not report:
        return film, []
    mixed = sound * 10 ** (gain[:, None] / 20)
    if tone.any():
        mixed = mixed + room(len(sound), speech - TONE, seed) * tone[:, None]
    # Lines keep their level, so the peaks do not grow beyond the added tone.
    mixed = np.clip(mixed, -1, 1)
    track, result = folder / "balanced.wav", folder / "balanced.mov"
    result.unlink(missing_ok=True)
    with wave.open(str(track), "wb") as out:
        out.setnchannels(2)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes((mixed * 32767).astype("<i2").tobytes())
    media.ff(
        result,
        *("-i", film, "-i", track, "-map", "0:v:0", "-map", "1:a:0"),
        *("-c:v", "copy", "-c:a", "pcm_s16le"),
    )
    return result, report


def foley(rows, doc, muted):
    """Order a sound for every beat that describes one, and for mute ones if asked."""
    result = []
    for row in rows:
        beat = row["beat"]
        described = beat.get("sound")
        silent = doc.get("foley") == "mute" and any(row is m for m in muted)
        if row["end"] - row["start"] < 1 or not (described or silent):
            continue
        result.append(
            dict(
                shot=row["shot"],
                beat=row["number"],
                provider="mmaudio",
                start=row["start"],
                end=row["end"],
                prompt=described or beat["do"],
                negative_prompt="music, speech, talking, singing",
                seed=doc["seed"],
                peak=DESCRIBED if described else GUESSED,
                fade_in=0.05,
                fade_out=0.1,
            )
        )
    return result


def mute(rows, speech):
    """Beats where something is done and next to nothing is heard."""
    return [
        r
        for r in rows
        if not r["beat"].get("say")
        and r["end"] - r["start"] >= 1
        and r["loud"] < speech - MUTE
    ]
