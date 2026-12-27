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


def test_preflight_accepts_resolved_output_paths(tmp_path):
    settings = dict(
        video_length=481,
        sliding_window_size=481,
        sliding_window_overlap=18,
        image_refs=["@outputs/in/a.png"],
        image_start="@outputs/in/b.png",
    )
    effective = dict(
        settings,
        image_refs=[str(tmp_path / "in" / "a.png")],
        image_start=str(tmp_path / "in" / "b.png"),
    )
    task = dict(
        settings=effective,
        inputs=[dict(role="image_refs"), dict(role="image_start")],
        window_plan=dict(total_frames=481, windows=[{}]),
    )
    preflight(dict(tasks=[task]), settings, "continuous", tmp_path)
    for key, other in (("image_refs", ["c.png"]), ("image_start", "c.png")):
        task["settings"] = dict(effective, **{key: other})
        with pytest.raises(ValueError, match=key):
            preflight(dict(tasks=[task]), settings, "continuous", tmp_path)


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
