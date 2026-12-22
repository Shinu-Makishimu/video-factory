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
