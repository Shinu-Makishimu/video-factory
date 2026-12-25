import wave

import pytest
from PIL import Image
from test_config import EXAMPLE

from video_factory.planner import plan
from video_factory.storage import read, write


def test_hybrid(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Image.new("RGB", (160, 96)).save("pier.png")
    doc = read(EXAMPLE)
    scene = doc["scenes"][0]
    line = scene["dialogue"][0]
    scene["dialogue"] = [line]
    action = scene["actions"][-1]
    action["actors"] = [line["speaker"]]
    line["action_id"] = action["id"]
    write("job.json", doc)
    before = plan("job.json")["units"][0]
    with wave.open("voice.wav", "wb") as w:
        w.setparams((1, 2, 16000, 0, "NONE", ""))
        w.writeframes(bytes(32000))
    line["replacement_file"] = "voice.wav"
    write("job.json", doc)
    result = plan("job.json")
    after = result["units"][0]
    assert before["request"] == after["request"]
    track = after["finish"]["dialogue"][0]
    assert track["end"] == scene["duration_seconds"]
    assert track["start"] == track["end"] - action["duration_seconds"]
    assert str(tmp_path / "voice.wav") in result["files"]
    del line["action_id"]
    write("job.json", doc)
    with pytest.raises(ValueError, match="action_id"):
        plan("job.json")
