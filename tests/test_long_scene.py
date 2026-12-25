from unittest.mock import Mock

import pytest
from PIL import Image
from test_config import EXAMPLE

from video_factory.generation import execute
from video_factory.planner import plan
from video_factory.postprocessing.media import ff
from video_factory.storage import digest, read, write


@pytest.fixture
def long_scene(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("VIDEO_FACTORY_CONFIG", raising=False)
    Image.new("RGB", (160, 96)).save("pier.png")
    doc = read(EXAMPLE)
    doc["generation"] = dict(
        width=160, height=96, mode="sliding_window", window_frames=481, frame_count=957
    )
    doc["presets"]["wide"]["aspect_ratio"] = "5:3"
    s = doc["scenes"][0]
    doc["duration_seconds"] = s["duration_seconds"] = 957 / 24
    s.pop("dialogue")
    s["references"] = [
        dict(role=k, asset="pier", description=k) for k in ("character", "prop")
    ]
    s["actions"] = [
        dict(id="one", action="First outfit", duration_seconds=20),
        dict(id="two", action="Second outfit", duration_seconds=477 / 24),
    ]
    write("job.json", doc)
    return doc


@pytest.mark.parametrize("frames", [957, 960])
def test_split(long_scene, frames):
    long_scene["duration_seconds"] = long_scene["scenes"][0]["duration_seconds"] = (
        frames / 24
    )
    long_scene["generation"]["frame_count"] = frames
    long_scene["scenes"][0]["actions"][1]["duration_seconds"] = frames / 24 - 20
    write("job.json", long_scene)
    u = plan("job.json")["units"][0]
    a, b = u["request"], u["continuations"][0]
    assert [a["keep_frames"], b["keep_frames"]] == [480, frames - 480]
    assert a["settings"]["video_length"] == b["settings"]["video_length"] == 481
    assert a["settings"]["image_refs"] == b["settings"]["image_refs"]
    assert "First outfit" not in b["settings"]["prompt"]
    assert "Second outfit" not in a["settings"]["prompt"]
    assert b["previous_frame"] and b["opening"] is None


def test_native_assembly(long_scene, tmp_path):
    originals = {}

    def generate(req, folder):
        if req["previous_frame"]:
            with Image.open(req["settings"]["image_start"]) as image:
                assert image.getpixel((0, 0))[0] > 240
        color = "blue" if req["previous_frame"] else "red"
        raw = ff(
            folder / "raw.mp4",
            "-f",
            "lavfi",
            "-i",
            f"color=c={color}:s=160x96:r=24",
            "-f",
            "lavfi",
            "-i",
            "sine=duration=21",
            "-t",
            481 / 24,
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
        )
        originals[raw] = digest(raw)
        return raw

    provider = Mock()
    provider.generate.side_effect = generate
    result = execute("job.json", provider=provider)
    q = read(result["qa"])
    assert q["frames"] == 957 and abs(q["drift"]) < 0.01
    assert provider.generate.call_count == 2
    assert all(p.is_file() and digest(p) == h for p, h in originals.items())


def test_reference_only_continuation(long_scene):
    doc = long_scene
    scene = doc["scenes"][0]
    scene["starting_frame"] = {"strategy": "reference_only"}
    doc["assets"]["previous"] = doc["assets"]["pier"]
    scene["references"][0]["asset"] = "previous"
    write("job.json", doc)
    u = plan("job.json")["units"][0]
    first = u["request"]["settings"]
    second = u["continuations"][0]["settings"]
    assert first["image_prompt_type"] == "" and second["image_prompt_type"] == "S"
    assert first["image_refs"] == second["image_refs"]
    assert "<Picture 3>" in second["prompt"]


@pytest.mark.parametrize("frames", [481, 482, 498, 528, 600, 648, 737, 738, 14400])
def test_continuous_timeline(long_scene, frames):
    doc = long_scene
    scene = doc["scenes"][0]
    doc["generation"] = dict(width=160, height=96)
    doc["duration_seconds"] = scene["duration_seconds"] = frames / 24
    scene["actions"] = [dict(id="a", action="Walk", duration_seconds=frames / 24)]
    write("job.json", doc)
    unit = plan("job.json")["units"][0]
    clips = [unit["request"], *unit.get("continuations", [])]
    retained = 0
    for i, clip in enumerate(clips):
        settings = clip["settings"]
        length = settings["video_length"]
        assert 124 <= length == settings["sliding_window_size"] <= 481
        assert (length - 5) % 17 == 0
        assert clip.get("previous_frame", False) == bool(i)
        keep = clip.get("keep_frames", length)
        assert 0 < keep <= length - int(bool(i))
        retained += keep
    assert retained == frames


@pytest.mark.parametrize(
    "bad",
    [
        {"window_frames": 498},
        {"window_frames": 480},
        {"window_overlap": 137},
        {"window_overlap": 17},
        {"window_overlap": 0},
        {"frame_count": 956},
    ],
)
def test_invalid_long_timing(long_scene, bad):
    long_scene["generation"].update(bad)
    write("job.json", long_scene)
    with pytest.raises(ValueError):
        plan("job.json")


def test_continued_speech(long_scene):
    doc = long_scene
    doc["generation"] = dict(width=160, height=96)
    first = doc["scenes"][0]
    first.update(
        duration_seconds=1, actions=[dict(id="a", action="Listen", duration_seconds=1)]
    )
    line = " ".join(f"word{i}" for i in range(22))
    doc["scenes"].append(
        dict(
            first,
            id="second",
            duration_seconds=25,
            previous_frame=True,
            dialogue=[dict(speaker="guide", language="English", text=line)],
            actions=[
                dict(id="b", action=f'Say "{line}"', duration_seconds=22),
                dict(id="c", action="Smile", duration_seconds=3),
            ],
        )
    )
    doc["duration_seconds"] = 26
    write("job.json", doc)
    unit = plan("job.json")["units"][1]
    a, b = unit["request"], unit["continuations"][0]
    assert a["previous_frame"] and b["previous_frame"]
    assert [a["keep_frames"], b["keep_frames"]] == [480, 120]
    assert a["settings"]["sliding_window_size"] == 481
    assert b["settings"]["sliding_window_size"] == 124
    assert "word20" not in a["settings"]["prompt"]
    assert "word19" not in b["settings"]["prompt"]
    assert 'From 0 to 2 seconds: Say "word20 word21"' in b["settings"]["prompt"]
    assert "From 2 to 5 seconds: Smile" in b["settings"]["prompt"]
    assert doc["scenes"][1]["dialogue"][0]["text"] == line


def test_continued_av_boundary(long_scene, tmp_path):
    import subprocess

    from video_factory.generation import generate_scene

    doc = long_scene
    scene = doc["scenes"][0]
    doc["generation"] = dict(width=160, height=96)
    doc["duration_seconds"] = scene["duration_seconds"] = 22
    scene["actions"] = [dict(id="a", action="Walk", duration_seconds=22)]
    write("job.json", doc)
    unit = plan("job.json")["units"][0]

    def generate(req, folder):
        second = req["previous_frame"]
        if second:
            with Image.open(req["settings"]["image_start"]) as image:
                assert image.getpixel((0, 0))[0] > 240
        length = req["settings"]["video_length"]
        # Put a white flash and a loud pulse on the repeated frame.
        color = "blue" if second else "red"
        signal = r"if(lt(n\,2000)\,0.9\,0.5)" if second else "0.25"
        return ff(
            folder / "raw.mov",
            "-f",
            "lavfi",
            "-i",
            f"color=c={color}:s=160x96:r=24",
            "-f",
            "lavfi",
            "-i",
            f"aevalsrc={signal}:s=48000:c=stereo",
            "-vf",
            "drawbox=color=white:t=fill:enable='eq(n,0)'",
            "-t",
            length / 24,
            "-c:v",
            "libx264",
            "-c:a",
            "pcm_s16le",
        )

    provider = Mock()
    provider.generate.side_effect = generate
    joined = generate_scene(provider, unit, tmp_path)

    def decode(*args):
        return subprocess.check_output(
            ["ffmpeg", "-v", "error", "-i", str(joined), *args, "-"]
        )

    pcm = decode("-map", "0:a", "-f", "s16le")
    assert pcm == b"\x00\x20" * (480 * 2000 * 2) + b"\x00\x40" * (48 * 2000 * 2)
    pixels = decode("-vf", "scale=1:1", "-pix_fmt", "rgb24", "-f", "rawvideo")
    assert len(pixels) == 528 * 3
    assert pixels[479 * 3] > 240 and pixels[480 * 3] < 10 and pixels[480 * 3 + 2] > 240


def test_invalid_payload_before_opening(long_scene, tmp_path):
    from video_factory.providers.wangp import WanGP

    req = plan("job.json")["units"][0]["request"]
    req["settings"]["sliding_window_size"] = 498
    req["opening"] = {"prompt": "Generate opening"}
    client = WanGP({})
    client.call = Mock()
    with pytest.raises(ValueError, match="481"):
        client.generate(req, tmp_path)
    client.call.assert_not_called()
