import runpy
import sys
from pathlib import Path

import pytest

from video_factory.qa import hybrid
from video_factory.storage import write

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "listen_benchmark.py"


@pytest.mark.parametrize("error", [None, "difference", "unavailable"])
def test_compare(tmp_path, monkeypatch, capsys, error):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("VIDEO_FACTORY_CONFIG", raising=False)
    write("factory.local.json", dict(python="python", speech_model="weights"))
    write(
        "surplus.json",
        dict(
            input="take",
            model="weights",
            script="one",
            language="en",
            output="original",
            device="cpu",
        ),
    )
    calls = []

    def fake(folder, name, cfg, source, output, **spec):
        calls.append((cfg["device"], spec["batch_size"]))
        assert output.parent == folder
        if error == "unavailable" and cfg["device"] == "cuda":
            raise RuntimeError("unavailable")
        if "script" in spec:
            stop = 2 if error == "difference" and cfg["device"] == "cuda" else 1
            write(output, dict(spans=[[0, stop]], remove=[], heard=""))
        else:
            write(output, [dict(spans=[], heard="") for slot in spec["slots"]])

    monkeypatch.setattr(hybrid, "worker", fake)
    monkeypatch.setattr("video_factory.postprocessing.media.length", lambda path: 31)
    monkeypatch.setattr(
        sys, "argv", ["listen", "--cpu-batch", "surplus.json", "take.mp4"]
    )
    assert runpy.run_path(str(SCRIPT))["main"]() == int(bool(error))
    assert calls == [("cpu", 1), ("cpu", 4), ("cuda", 4), ("cpu", 1), ("cuda", 1)]
    assert not Path("original").exists()
    output = capsys.readouterr()
    assert "cuda batch=4:" in output.out
    if error == "difference":
        assert "$.spans[0][1]" in output.out
    if error == "unavailable":
        assert "unavailable" in output.err
