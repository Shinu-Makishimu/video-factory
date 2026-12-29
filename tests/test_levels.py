import subprocess
from unittest.mock import Mock

import numpy as np
import pytest

from video_factory.director import levels
from video_factory.postprocessing import media


def beats(*rows):
    """Rows of shot, seconds and whether somebody speaks."""
    shots = {}
    for shot, seconds, say in rows:
        beat = dict(do="moves", frames=seconds * levels.FPS)
        if say:
            beat["say"] = dict(who="a", text="b")
        shots.setdefault(shot, []).append(beat)
    units, start = [], 0
    for group in shots.values():
        units.append(dict(start_frame=start))
        start += sum(b["frames"] for b in group)
    return levels.segments([dict(id=k, beats=v) for k, v in shots.items()], units)


def film(folder, *parts):
    """Noise at the given levels in decibels, one entry for each second."""
    rng = np.random.default_rng(1)
    sound = [
        rng.standard_normal((levels.RATE, 2)) * 10 ** (level / 20) for level in parts
    ]
    raw = folder / "raw.f32"
    raw.write_bytes(np.concatenate(sound).astype("<f4").tobytes())
    out = folder / "film.mov"
    media.ff(
        out,
        *("-f", "lavfi", "-i", f"color=s=64x64:r=24:d={len(parts)}"),
        *("-f", "f32le", "-ar", levels.RATE, "-ac", 2, "-i", raw),
        *("-c:v", "libx264", "-c:a", "pcm_f32le", "-shortest"),
    )
    return out


def seconds(path):
    rows = levels.loudness(levels.samples(path))
    return [float(np.median(rows[i : i + 20])) for i in range(0, len(rows) - 19, 20)]


def test_loud_background_goes_down_and_dead_one_gets_room_tone(tmp_path):
    parts = beats(
        ("fan", 3, False), ("talk", 2, True), ("still", 2, False), ("bang", 1, False)
    )
    src = film(tmp_path, -22, -22, -22, -15, -15, -90, -90, -18)
    out, report = levels.balance(src, parts, tmp_path)
    after = seconds(out)
    assert after[1] == pytest.approx(-32, abs=0.6)
    assert after[3] == pytest.approx(-15, abs=0.3)
    assert after[6] == pytest.approx(-15 - levels.TONE, abs=2)
    # A short loud beat is an event.
    assert after[7] == pytest.approx(-18, abs=0.3)
    assert [r["shot"] for r in report] == ["fan", "still"]
    assert media.info(out)[0] == media.info(src)[0]


def test_even_film_and_film_without_words_stay_as_they_are(tmp_path):
    src = film(tmp_path, -15, -38)
    assert levels.balance(src, beats(("a", 1, True), ("b", 1, False)), tmp_path) == (
        src,
        [],
    )
    assert levels.balance(src, beats(("a", 2, False)), tmp_path) == (src, [])


def test_background_glides_inside_a_take_beside_the_line():
    rows = [
        dict(p, background=b, loud=-15)
        for p, b in zip(beats(("a", 2, False), ("a", 2, True)), (-20, -20), strict=True)
    ]
    gain, _ = levels.curves(rows, -15, 4 * levels.RATE)
    assert gain[levels.RATE] == -levels.DEEPEST_CUT
    # The words keep their level from their very first sample.
    assert gain[2 * levels.RATE :] == pytest.approx(0)
    assert abs(np.diff(gain)).max() < 0.001


def test_sounds_for_described_and_mute_beats():
    parts = beats(("a", 2, False), ("a", 2, False), ("b", 2, True))
    parts[0]["beat"]["sound"] = "a heavy lid falls shut"
    rows = [
        dict(p, background=-60, loud=loud)
        for p, loud in zip(parts, (-20, -55, -15), strict=True)
    ]
    muted = levels.mute(rows, -15)
    assert [m["number"] for m in muted] == [2]
    made = levels.foley(rows, dict(seed=3), muted)
    assert [(m["prompt"], m["start"], m["end"]) for m in made] == [
        ("a heavy lid falls shut", 0, 2)
    ]
    made = levels.foley(rows, dict(seed=3, foley="mute"), muted)
    assert [m["peak"] for m in made] == [levels.DESCRIBED, levels.GUESSED]


def test_generated_sound_gets_its_peak(tmp_path, monkeypatch):
    src = film(tmp_path, -40)
    media.peaked(tmp_path, src, -9)
    log = subprocess.run(
        ["ffmpeg", "-i", str(tmp_path / "peaked.wav"), "-af", "volumedetect"]
        + ["-f", "null", "-"],
        capture_output=True,
        text=True,
    ).stderr
    assert "max_volume: -9.0 dB" in log
    quiet = Mock(stderr="max_volume: -91.0 dB")
    monkeypatch.setattr(media.subprocess, "run", lambda *a, **kw: quiet)
    with pytest.raises(ValueError, match="silent"):
        media.peaked(tmp_path, src, -9)
