import json
from pathlib import Path

import pytest

from video_factory.configuration import check
from video_factory.configuration.migrate import migrate
from video_factory.storage import read, write

EXAMPLE = Path(__file__).parents[1] / "examples" / "short.json"


def test_schema():
    doc = read(EXAMPLE)
    check(doc)
    doc["scenes"][0]["generation"] = {"sead": 42}
    with pytest.raises(ValueError, match="sead"):
        check(doc)


def test_nested(tmp_path):
    doc = read(EXAMPLE)
    scene = doc["scenes"][0]
    legacy = dict(
        version=2,
        title="test",
        assets=doc["assets"],
        references=[],
        characters=doc["characters"],
        starting_frame=scene["starting_frame"],
        actions=scene["actions"],
        generation=dict(
            mode="continuous",
            width=1024,
            height=576,
            fps=24,
            seed=7,
            native_audio=True,
            frame_count=481,
            window_frames=481,
            duration_seconds=doc["duration_seconds"],
        ),
        post_processing=dict(
            output_width=1024,
            output_height=576,
            captions=dict(enabled=False),
            soundtrack=dict(mode="native"),
        ),
    )
    write(tmp_path / "input/base.json", legacy)
    write(
        tmp_path / "edit.json",
        dict(version=3, scenario="input/base.json", mix=dict(native=1)),
    )
    for path in ["input/base.json", "edit.json"]:
        result = migrate(tmp_path / path, tmp_path / "public/new.json")
        check(result)
        assert result["assets"]["pier"] == "../input/pier.png"
        assert result["scenes"][0]["finish"]["mix"]["native"] == 1
        assert "scenario" not in json.dumps(result)
