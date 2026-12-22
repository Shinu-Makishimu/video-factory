import pytest
from PIL import Image
from test_config import EXAMPLE

from video_factory.planner import plan
from video_factory.storage import read, write


@pytest.fixture
def scenario(tmp_path):
    path = tmp_path / "scenario.json"
    write(path, read(EXAMPLE))
    Image.new("RGB", (128, 64)).save(tmp_path / "pier.png")
    return path


def test_request(scenario, monkeypatch):
    monkeypatch.chdir(scenario.parent.parent)
    request = plan(scenario)["units"][0]["request"]
    s = request["settings"]
    assert s["video_length"] == s["sliding_window_size"] == 481
    assert s["num_inference_steps"] == 8 and s["force_fps"] == 24
    assert s["image_start"] == str(scenario.parent / "pier.png")
    assert request["native_audio"] and "Last crossing" in s["prompt"]


@pytest.mark.parametrize(
    "bad",
    [
        {"steps": 7},
        {"width": 1023},
        {"window_frames": 107},
        {"aspect_ratio": "4:3"},
        {"fps": 30},
        {"frame_count": 480},
    ],
)
def test_limits(scenario, bad):
    doc = read(scenario)
    doc["scenes"][0]["generation"] = bad
    write(scenario, doc)
    with pytest.raises(ValueError):
        plan(scenario)


def test_dependencies(scenario):
    doc = read(scenario)
    doc["scenes"].append(
        dict(doc["scenes"][0], id="two", previous_frame=True, generation={"seed": 77})
    )
    doc["duration_seconds"] *= 2
    write(scenario, doc)
    second = plan(scenario)["units"][1]
    assert (
        second["depends_on"] == ["pier"] and second["request"]["settings"]["seed"] == 77
    )
