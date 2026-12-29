import subprocess
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from video_factory import generation, postprocessing
from video_factory.director import load, orders, produce, review, scenario
from video_factory.planner import plan
from video_factory.postprocessing import Cache, media
from video_factory.postprocessing.footsteps import decode
from video_factory.storage import read, write


@pytest.fixture
def direction(tmp_path, monkeypatch):
    monkeypatch.delenv("VIDEO_FACTORY_CONFIG", raising=False)
    path = tmp_path / "direction.json"
    write(
        path,
        dict(
            direction=1,
            title="Test",
            seed=1,
            style="plain",
            places={"place": dict(look="empty")},
            setups={"fixed": dict(place="place", camera="wide")},
            shots=[
                dict(
                    id="first",
                    setup="fixed",
                    start=dict(show="empty"),
                    beats=[dict(do="hold", seconds=2)],
                ),
                dict(
                    id="second",
                    setup="fixed",
                    beats=[dict(do="hold", seconds=1.11), dict(do="hold")],
                ),
            ],
        ),
    )
    return path


def tone(path, hz=400):
    return media.ff(path, "-f", "lavfi", "-i", f"sine=f={hz}:r=48000:d=1", "-ac", 2)


@pytest.mark.parametrize(
    "change",
    [
        dict(file="missing.wav"),
        dict(file="direction.json"),
        dict(beat=0),
        dict(beat=3),
        dict(at=-1),
        dict(at=5.125),
        dict(beat=2, at=4.1),
        dict(gain_db=100),
        dict(fade_in=-1),
        dict(fade_out=601),
        dict(pan=-2),
        dict(muffled=1),
    ],
)
def test_lint_names_shot(direction, change):
    doc = read(direction)
    tone(direction.parent / "tone.wav")
    doc["shots"][1]["effects"] = [{"file": "tone.wav", "at": 0, **change}]
    write(direction, doc)
    with pytest.raises(ValueError, match="shot second"):
        produce.direct(direction, until="lint")


def test_effects_leave_scene_inputs_unchanged(direction, tmp_path):
    cache = Cache(tmp_path)
    picture = tmp_path / "frame.png"
    Image.new("RGB", (1024, 576)).save(picture)

    def compile_inputs():
        doc = load(direction)
        shots, _ = review(doc)
        keys = orders(doc, shots)
        job = tmp_path / "job.json"
        write(job, scenario(doc, shots, dict.fromkeys(keys, str(picture))))
        units = plan(job)["units"]
        return (
            keys,
            read(job),
            [generation.media_key(u, u["request"], cache, None) for u in units],
        )

    before = compile_inputs()
    doc = read(direction)
    doc["shots"][0]["effects"] = [dict(file="tone.wav", at=0.1)]
    write(direction, doc)
    tone(tmp_path / "tone.wav")
    assert before == compile_inputs()


def test_effect_mix(tmp_path):
    low = tone(tmp_path / "low.wav")
    high = tone(tmp_path / "high.wav", 6000)

    def mix(name, *tracks):
        folder = tmp_path / name
        folder.mkdir()
        return decode(media.mix(folder, tracks, 1, {}), 2)

    original = decode(low, 2)
    dry = ("native", low, {})
    start = 12347
    track = ("effects", low, dict(start=start / 48000, volume=0.5, pan=-1))
    audio = mix("sum", dry, track, track)
    assert len(audio) == 48000
    np.testing.assert_allclose(audio[:, 1], original[:, 1], atol=1e-6)
    np.testing.assert_allclose(audio[:start, 0], original[:start, 0], atol=1e-6)
    np.testing.assert_allclose(
        audio[start:, 0], original[start:, 0] + original[:-start, 0], atol=1e-6
    )
    filtered = mix(
        "filter",
        ("effects", low, dict(muffled=True, pan=-1)),
        ("effects", high, dict(muffled=True, pan=1)),
    )
    assert 0.55 < filtered[1000:, 0].std() / original[:, 0].std() < 0.7
    assert filtered[1000:, 1].std() < filtered[1000:, 0].std() * 0.04
    faded = mix("fade", ("effects", low, dict(fade_in=0.2, fade_out=0.2)))
    for edge in (faded[:960], faded[-960:]):
        assert 0 < edge.std() < faded[20000:30000].std() * 0.1


def test_short_peak_limits_master_gain(tmp_path):
    track = ("effects", tone(tmp_path / "tone.wav"), dict(start=0.999, volume=15))
    audio = decode(media.mix(tmp_path, [track, track], 1, dict(lufs=-16)), 2)
    assert np.max(abs(audio)) == pytest.approx(10 ** (-2 / 20), abs=0.01)


def video(path):
    return subprocess.check_output(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(path),
            "-map",
            "0:v",
            "-c",
            "copy",
            "-f",
            "hash",
            "-",
        ]
    )


def test_effects_only(direction, tmp_path, monkeypatch):
    doc = read(direction)
    tone(tmp_path / "tone.wav")
    doc["shots"][0]["effects"] = [dict(file="tone.wav", at=5, pan=-1)]
    doc["shots"][1]["effects"] = [
        dict(file="tone.wav", beat=2, at=17 / 48000, gain_db=-6, pan=1),
        dict(file="tone.wav", at=5),
    ]
    write(direction, doc)
    film = media.ff(
        tmp_path / "film.mp4",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=96x64:rate=24",
        "-frames:v",
        247,
    )
    picture = tmp_path / "frame.png"
    Image.new("RGB", (1024, 576)).save(picture)

    def execute(path, **kwargs):
        if path.name == "scenario.json":
            return dict(final=str(film), run_id="test", status="completed")
        finish = plan(path)["units"][0]["finish"]
        assert finish["mix"]["lufs"] == produce.LOUDNESS
        assert finish["effects"][1]["volume"] == pytest.approx(10 ** (-6 / 20))
        return postprocessing.run(path, tmp_path / "cache", document=finish)

    monkeypatch.setattr(produce, "execute", execute)
    monkeypatch.setattr(produce, "environment", lambda: dict(runs=tmp_path))
    monkeypatch.setattr(
        produce,
        "storyboard",
        lambda provider, keys, *args: (dict.fromkeys(keys, str(picture)), []),
    )
    result = produce.direct(direction, provider=object())
    assert (
        result["effects"]
        == read(Path(result["scenario"]).with_name("report.json"))["effects"]
    )
    assert [round(e["film_time"] * 48000) for e in result["effects"]] == [
        5 * 48000,
        (124 + 27) * 2000 + 17,
        124 * 2000 + 5 * 48000,
    ]
    assert video(result["film"]) == video(film)
    loudness, peak = media.levels(["-i", result["film"]], "[0:a]anull")
    assert loudness == pytest.approx(produce.LOUDNESS, abs=0.5)
    assert peak <= -2
    audio = decode(next((tmp_path / "cache" / "mix").rglob("mix.wav")), 2)
    assert len(audio) == 247 * 2000
    assert np.max(abs(audio)) <= 0.851
    assert audio[249000:255000, 0].std() > 0.01
    assert audio[305000:310000, 1].std() > 0.01
    assert audio[-3000:].std() > 0.01
