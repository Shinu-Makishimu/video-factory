import subprocess
from pathlib import Path

import pytest
from PIL import Image

from video_factory.audio.master import pcm_hash
from video_factory.generation import execute
from video_factory.planner import plan
from video_factory.postprocessing.media import ff
from video_factory.storage import digest, read, write


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("VIDEO_FACTORY_CONFIG", raising=False)
    return tmp_path


@pytest.mark.parametrize("seconds,ext", [(60, "mp3"), (600, "wav")])
def test_master(workspace, seconds, ext):
    duration = seconds // 2
    src = ff(
        workspace / "clip.mp4",
        "-f",
        "lavfi",
        "-i",
        f"color=c=blue:s=64x64:r=24:d={duration}",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
    )
    audio = ff(
        workspace / f"master.{ext}",
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency=817:sample_rate=48000:duration={seconds}",
    )
    original = [digest(src), digest(audio)]
    doc = dict(
        version=4,
        title="Album",
        soundtrack={"file": audio.name},
        scenes=[
            dict(id="one", duration_seconds=duration, finish={"source": src.name}),
            dict(id="two", duration_seconds="remaining", finish={"source": src.name}),
        ],
    )
    write("album.json", doc)
    result = execute("album.json")
    qa = read(result["qa"])
    assert (
        qa["frames"] == seconds * 24 and qa["offset"] == 0 and abs(qa["drift"]) < 0.001
    )
    assert pcm_hash(audio) == pcm_hash(result["final"])
    assert [digest(src), digest(audio)] == original
    assert plan("album.json")["units"][1]["samples"] == [
        duration * 48000,
        seconds * 48000,
    ]
    pts = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v",
            "-show_entries",
            "packet=pts_time",
            "-of",
            "csv=p=0",
            result["final"],
        ],
        text=True,
    )
    assert all(abs(float(t) - i / 24) < 1e-5 for i, t in enumerate(pts.splitlines()))


def project(root):
    Image.new("RGB", (160, 96)).save(root / "still.png")
    scenes = [
        dict(
            id=name,
            duration_seconds=1,
            starting_frame=dict(strategy="provided", asset="still"),
            actions=[dict(id="shot", duration_seconds="remaining", action=name)],
            generation={"seed": i + 1},
        )
        for i, name in enumerate(["a", "b", "c"])
    ]
    scenes[1]["previous_frame"] = True
    return dict(
        version=4,
        title="Test",
        assets={"still": "still.png"},
        generation=dict(width=160, height=96, native_audio=False),
        duration_seconds=3,
        scenes=scenes,
    )


def test_recovery(workspace):
    doc = project(workspace)
    write("job.json", doc)
    calls = []

    class Fake:
        def generate(self, req, folder):
            settings = req["settings"]
            calls.append(settings["seed"])
            if settings["seed"] == 2:
                assert Path(settings["image_start"]).name == "last.png"
                if len(calls) == 2:
                    raise RuntimeError("interrupted")
            return ff(
                folder / "raw.mp4",
                "-f",
                "lavfi",
                "-i",
                "color=c=red:s=160x96:r=24",
                "-frames:v",
                settings["video_length"],
                "-c:v",
                "libx264",
            )

    provider = Fake()
    with pytest.raises(RuntimeError):
        execute("job.json", provider=provider)
    run = read(next(Path("runs").glob("*/status.json")))["run_id"]
    result = execute(run_id=run, provider=provider)
    assert calls == [1, 2, 2, 3]
    assert read(result["qa"])["frames"] == 72
    second = execute(run_id=run, scene="c", provider=provider)
    assert calls == [1, 2, 2, 3, 3]
    assert result["scenes"][0]["master"] == second["scenes"][0]["master"]
    assert result["scenes"][2]["master"] != second["scenes"][2]["master"]
    assert (
        execute(run_id=second["run_id"], provider=provider)["final"] == second["final"]
    )
    assert len(calls) == 5


def test_singing_intervals(workspace, monkeypatch):
    doc = project(workspace)
    doc.pop("duration_seconds")
    doc["scenes"][-1]["duration_seconds"] = "remaining"
    doc["scenes"][1]["singing"] = dict(
        seed=1, prompt="Sing", face=[16, 0, 96], mouth=[48, 52, 32, 24]
    )
    doc["soundtrack"] = {"file": "song.wav", "start_seconds": 0.25}
    ff(
        workspace / "song.wav",
        "-f",
        "lavfi",
        "-i",
        "sine=sample_rate=44100:duration=3.261",
    )
    write("job.json", doc)
    units = plan("job.json")["units"]
    assert units[1]["samples"] == [55125, 99225]
    assert [u["models"] for u in units] == [[], ["infinitetalk"], []]
    assert units[2]["frames"] == 24
    doc["scenes"][1]["singing"]["mouth"][0] = 140
    write("job.json", doc)
    with pytest.raises(ValueError, match="mouth"):
        plan("job.json")


def test_static_patch_and_master(workspace, monkeypatch):
    from video_factory.postprocessing import singing
    from video_factory.postprocessing.media import info

    monkeypatch.setattr("video_factory.generation.verify_workers", lambda *args: None)
    src = ff(
        workspace / "input.mp4",
        "-f",
        "lavfi",
        "-i",
        "color=red:s=160x96:r=24:d=1",
        "-c:v",
        "libx264",
    )
    track = ff(
        workspace / "music.wav",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=508:duration=2:sample_rate=44100",
    )
    lip = dict(face=[32, 0, 96], mouth=[64, 48, 32, 24], prompt="Sing", seed=1)
    doc = dict(
        version=4,
        title="Singer",
        soundtrack={"file": track.name},
        scenes=[
            dict(id="street", duration_seconds=1, finish={"source": src.name}),
            dict(
                id="verse", duration_seconds=1, finish={"source": src.name}, singing=lip
            ),
        ],
    )
    write("job.json", doc)
    calls = []

    def worker(folder, settings, video):
        calls.append(settings)
        assert video and settings["video_prompt_type"] == "GUV"
        assert info(settings["video_guide"])[2:4] == (384, 384)
        return ff(
            folder / "mock.mp4",
            "-f",
            "lavfi",
            "-i",
            "color=blue:s=384x384:r=25:d=2",
            "-c:v",
            "libx264",
        )

    monkeypatch.setattr(singing, "generate", worker)
    result = execute("job.json")
    assert len(calls) == 1
    assert all(Path(item["interval"]).is_file() for item in result["scenes"])
    assert pcm_hash(track) == pcm_hash(result["final"])
    patched = result["scenes"][1]["performance"]

    def pixels(path):
        return subprocess.check_output(
            [
                "ffmpeg",
                "-v",
                "error",
                "-i",
                str(path),
                "-frames:v",
                "1",
                "-pix_fmt",
                "gray",
                "-f",
                "rawvideo",
                "-",
            ]
        )

    base, after = pixels(src), pixels(patched)
    changed = [
        divmod(i, 160)
        for i, (a, b) in enumerate(zip(base, after, strict=True))
        if a != b
    ]
    assert changed and all(48 <= y < 72 and 64 <= x < 96 for y, x in changed)
    assert execute(run_id=result["run_id"])["final"] == result["final"]
    assert len(calls) == 1
    track.write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="Inputs changed|soundtrack"):
        execute(run_id=result["run_id"])


def test_public_music_example(workspace):
    doc = read(Path(__file__).parents[1] / "examples" / "music-video.json")
    Image.new("RGB", (1024, 576)).save("singer.png")
    ff(workspace / "song.wav", "-f", "lavfi", "-i", "sine=duration=42.125")
    write("job.json", doc)
    units = plan("job.json")["units"]
    assert (
        units[0]["frames"] == 192
        and units[0]["request"]["settings"]["video_length"] == 192
    )
    assert units[1]["request"]["opening"]["image_refs"] == []
    assert units[1]["continuations"][0]["previous_frame"]
    assert units[1]["samples"][0] == units[0]["samples"][1]


def test_fractional_cuts_and_nonintegral_samples(workspace):
    song = ff(
        workspace / "track.wav",
        "-f",
        "lavfi",
        "-i",
        "sine=duration=1.011:sample_rate=44100",
    )
    doc = project(workspace)
    doc.pop("duration_seconds")
    doc["soundtrack"] = {"file": song.name}
    for scene in doc["scenes"]:
        scene["duration_seconds"] = 0.27
    doc["scenes"][-1]["duration_seconds"] = "remaining"
    write("job.json", doc)
    units = plan("job.json")["units"]
    assert [u["frames"] for u in units] == [6, 7, 11]
    assert units[1]["samples"] == [11025, round(13 * 44100 / 24)]

    class Fake:
        def generate(self, req, folder):
            return ff(
                folder / "raw.mp4",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=160x96:rate=24",
                "-frames:v",
                req["settings"]["video_length"],
                "-c:v",
                "libx264",
            )

    result = execute("job.json", provider=Fake())
    assert pcm_hash(result["final"]) == pcm_hash(song)
    assert read(result["qa"])["frames"] == 24
