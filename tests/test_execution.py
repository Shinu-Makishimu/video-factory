import shutil
from pathlib import Path
from unittest.mock import Mock

import pytest
from test_config import EXAMPLE

from video_factory.cli import main
from video_factory.generation import execute
from video_factory.postprocessing.media import ff
from video_factory.providers import UncertainJob, wangp
from video_factory.providers.wangp import WanGP
from video_factory.storage import digest, read, write


@pytest.fixture
def movie(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("VIDEO_FACTORY_CONFIG", raising=False)
    source = ff(
        tmp_path / "input.mp4",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=160x96:rate=25:duration=2",
        "-f",
        "lavfi",
        "-i",
        "sine=duration=2",
        "-c:v",
        "libx264",
        "-c:a",
        "aac",
    )
    shutil.copy(EXAMPLE.with_name("finish.json"), tmp_path / "finish.json")
    return source


def test_cli(movie, capsys):
    before = digest(movie)
    assert main(["render", "finish.json"]) == 0
    import json

    state = json.loads(capsys.readouterr().out)
    assert Path(state["final"]).is_file()
    assert execute(run_id=state["run_id"])["final"] == state["final"]
    second = execute(run_id=state["run_id"], scene="test")
    assert second["final"] != state["final"] and digest(movie) == before
    movie.write_bytes(b"bad")
    with pytest.raises(ValueError, match="Inputs changed|Invalid scene"):
        execute(run_id=state["run_id"])


def test_unknown_submission(tmp_path):
    client = WanGP({"outputs": tmp_path})
    client.call = Mock(
        side_effect=[{"settings": {}}, {"valid": True}, TimeoutError("lost response")]
    )
    with pytest.raises(UncertainJob) as lost:
        client.submit("image", {"image_refs": []}, tmp_path, None)
    assert isinstance(lost.value.__cause__, TimeoutError)
    with pytest.raises(RuntimeError, match="Uncertain"):
        client.submit("image", {}, tmp_path, None)
    assert client.call.call_count == 3


def test_job_of_a_dead_server_is_submitted_again(tmp_path, monkeypatch):
    monkeypatch.setattr(wangp, "ensure_server", lambda *a: None)
    monkeypatch.setattr(wangp, "session", lambda endpoint: current)
    client = WanGP({"outputs": tmp_path, "endpoint": "here"})
    current = "first"
    client.call = Mock(side_effect=[{"settings": {}}, {"valid": True}, TimeoutError()])
    with pytest.raises(UncertainJob):
        client.submit("image", {"image_refs": []}, tmp_path, None)
    # The same server may still be working on it, an unknown one may too.
    for current in ("first", None):
        with pytest.raises(UncertainJob, match="Uncertain"):
            client.submit("image", {"image_refs": []}, tmp_path, None)
    current = "second"
    client.call = Mock(side_effect=[{"settings": {}}, {"valid": False}])
    with pytest.raises(ValueError, match="refused or busy"):
        client.submit("image", {"image_refs": []}, tmp_path, None)
    assert len(list(tmp_path.glob("image-lost-*.json"))) == 1


def test_receipt(movie):
    client = WanGP({"outputs": movie.parent})
    record = dict(
        status="returned",
        result=dict(
            job_id="abc",
            result=dict(
                success=True,
                gallery_items=[
                    dict(
                        task_id="mcp_abc_1",
                        media_type="video",
                        role="final",
                        path="@outputs/input.mp4",
                    )
                ],
            ),
        ),
    )
    write(movie.parent / "video.json", record)
    raw = client.submit("video", {}, movie.parent, "continuous")
    assert digest(raw) == digest(movie)
    assert client.submit("video", {}, movie.parent, "continuous") == raw


def test_provider_retry(movie):
    from PIL import Image

    Image.new("RGB", (160, 96)).save("pier.png")
    doc = read(EXAMPLE)
    doc["generation"] = dict(width=160, height=96)
    doc["presets"]["wide"]["aspect_ratio"] = "5:3"
    doc["duration_seconds"] = doc["scenes"][0]["duration_seconds"] = doc["scenes"][0][
        "actions"
    ][0]["duration_seconds"] = 107 / 24
    write("job.json", doc)
    raw = ff(
        movie.parent / "generated.mp4",
        "-i",
        movie,
        "-vf",
        "fps=24,tpad=stop_mode=clone:stop_duration=4",
        "-af",
        "apad",
        "-t",
        124 / 24,
        "-c:v",
        "libx264",
        "-c:a",
        "aac",
    )
    provider = Mock()
    provider.generate.side_effect = [ValueError("busy"), raw]
    with pytest.raises(RuntimeError):
        execute("job.json", provider=provider)
    status = read(next(Path("runs").glob("*/status.json")))
    assert status["status"] == "failed" and "busy" in status["errors"]
    result = execute(run_id=status["run_id"], provider=provider)
    assert read(result["qa"])["frames"] == 107
    assert result["status"] == "completed"
