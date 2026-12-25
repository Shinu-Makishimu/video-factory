import pytest
from test_config import EXAMPLE

from video_factory.cli import main
from video_factory.planner import plan
from video_factory.providers.h3 import preflight
from video_factory.providers.local import verify_workers
from video_factory.storage import environment, read, write


def test_environment(tmp_path, monkeypatch):
    config = tmp_path / "settings.json"
    monkeypatch.setenv("VIDEO_FACTORY_CONFIG", str(config))
    write(config, {"installed": "all"})
    with pytest.raises(ValueError, match="installed"):
        environment()
    with pytest.raises(ValueError, match="weights"):
        verify_workers({}, ["mmaudio"])


def test_missing(tmp_path, capsys):
    write(tmp_path / "broken.json", read(EXAMPLE))
    assert main(["validate", str(tmp_path / "broken.json")]) == 1
    assert "pier.png" in capsys.readouterr().err


def test_preflight():
    settings = dict(
        video_length=481,
        sliding_window_size=481,
        sliding_window_overlap=18,
        seed=88,
        image_refs=["example"],
    )
    task = dict(
        settings=settings,
        inputs=[dict(role="image_refs")],
        window_plan=dict(total_frames=481, windows=[{}]),
    )
    preflight(dict(tasks=[task]), settings, "continuous")
    task["settings"] = dict(settings, sliding_window_overlap=35)
    with pytest.raises(ValueError, match="overlap"):
        preflight(dict(tasks=[task]), settings, "continuous")
    task["settings"] = dict(settings, seed=89)
    with pytest.raises(ValueError, match="seed"):
        preflight(dict(tasks=[task]), settings, "continuous")


def test_timeline(tmp_path):
    doc = read(EXAMPLE)
    doc["duration_seconds"] = 601
    write(tmp_path / "invalid.json", doc)
    with pytest.raises(ValueError, match="600"):
        plan(tmp_path / "invalid.json")


def test_no_episode_submission(tmp_path, monkeypatch):
    from video_factory.assembly import single

    with pytest.raises(ValueError, match="one scene"):
        single({"units": [{}, {}]})
