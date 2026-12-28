"""Failed jobs, failed samples and evidence for the clip in the edit."""

from pathlib import Path
from unittest.mock import Mock

import cv2
import numpy as np
import pytest

from video_factory import generation
from video_factory.images import read_image, write_image
from video_factory.providers.wangp import WanGP
from video_factory.qa import continuity, edited
from video_factory.storage import read, write


def job(success, **extra):
    items = [
        dict(
            task_id="mcp_abc_1",
            media_type="video",
            role="final",
            path="@outputs/made.mp4",
        )
    ]
    result = dict(success=success, gallery_items=items if success else [], errors=[])
    return dict(job_id="abc", result=result, **extra)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr("video_factory.providers.wangp.preflight", lambda *args: None)
    (tmp_path / "made.mp4").write_bytes(b"video")
    client = WanGP({"outputs": tmp_path})
    client.folder = tmp_path / "work"
    client.folder.mkdir()
    client.run = lambda: client.submit(
        "video", {"image_refs": []}, client.folder, "continuous"
    )
    return client


def test_failed_job_can_retry(client):
    client.call = Mock(
        side_effect=[{"valid": True}, job(False), {"valid": True}, job(True)]
    )
    with pytest.raises(RuntimeError, match="job failed"):
        client.run()
    assert read(client.folder / "video.json")["status"] == "failed"
    assert client.run().read_bytes() == b"video"
    first, second = [
        c.kwargs["request_id"]
        for c in client.call.call_args_list
        if c.args[0] == "wangp_generate"
    ]
    assert first != second
    (old,) = client.folder.glob("video-failed-*.json")
    assert read(old)["request_id"] == first
    assert client.run() and client.call.call_count == 4


def test_older_failed_receipt_can_retry(client):
    write(client.folder / "video.json", dict(status="returned", result=job(False)))
    client.call = Mock(side_effect=[{"valid": True}, job(True)])
    assert client.run().is_file()


@pytest.mark.parametrize(
    "record",
    [
        dict(status="submitted"),
        dict(status="returned", result=dict(job_id="abc", result=None)),
        dict(status="returned", result=job(False, done=False)),
        dict(status="returned", result=job(False, waiting_timed_out=True)),
    ],
)
def test_ambiguous_job_is_never_resent(client, record):
    write(client.folder / "video.json", record)
    client.call = Mock()
    for _ in range(2):
        with pytest.raises(RuntimeError, match="Uncertain|ambiguous"):
            client.run()
    client.call.assert_not_called()


@pytest.mark.parametrize("recovers", [True, False])
def test_failed_sample_keeps_original(tmp_path, monkeypatch, recovers):
    unit = dict(id="one", request=dict(settings=dict(seed=1)))
    snapshot = dict(units=[unit], continuity=dict(mode="strict", limit=2))

    def render(current, attempt):
        if attempt == 1 or attempt and not recovers:
            raise RuntimeError("out of memory")
        return tmp_path / f"{attempt}.mp4", dict(qa=str(attempt))

    monkeypatch.setattr(
        continuity,
        "assess",
        lambda unit, entry, *args: (dict(blocked=entry["qa"] == "0"), None),
    )
    monkeypatch.setattr(continuity, "eligible", lambda *args: True)
    src, entry, _ = generation.guarded(
        snapshot, unit, render, None, {}, tmp_path / "status.json"
    )
    assert src.name == ("2.mp4" if recovers else "0.mp4")
    assert entry["attempts"][1]["errors"] == ["out of memory"]
    assert [a["eligible"] for a in entry["attempts"]] == [False, False, recovers]
    assert read(tmp_path / "attempts" / "0.json") == entry["attempts"]


@pytest.mark.parametrize(
    "reply", [TimeoutError("lost response"), job(False, waiting_timed_out=True)]
)
def test_uncertain_sample_stops_retries(client, monkeypatch, reply):
    root = client.folder
    unit = dict(id="one", request=dict(settings=dict(seed=1)))
    snapshot = dict(units=[unit], continuity=dict(mode="strict", limit=3))
    monkeypatch.setattr(continuity, "assess", lambda *args: (dict(blocked=True), None))
    client.call = Mock(side_effect=[{"valid": True}, reply])

    def render(current, attempt):
        if attempt:
            work = root / f"retry-{attempt}"
            work.mkdir(exist_ok=True)
            client.submit("video", {"image_refs": []}, work, "continuous")
        return root / "0.mp4", dict(qa="0")

    # The second pass is a resume. It must not submit either.
    for _ in range(2):
        src, entry, _ = generation.guarded(
            snapshot, unit, render, None, {}, root / "status.json"
        )
        assert src.name == "0.mp4"
        assert [a["attempt"] for a in entry["attempts"]] == [0, 1]
        assert "video.json" in entry["attempts"][1]["errors"][0]
        assert client.call.call_count == 2


def test_failed_original_still_fails(tmp_path):
    unit = dict(id="one", request=dict(settings=dict(seed=1)))
    snapshot = dict(units=[unit], continuity=dict(mode="strict", limit=1))
    render = Mock(side_effect=RuntimeError("out of memory"))
    with pytest.raises(RuntimeError, match="out of memory"):
        generation.guarded(snapshot, unit, render, None, {}, tmp_path / "status.json")
    assert render.call_count == 1


def test_only_new_unavailable_checks_reject(tmp_path):
    qa = tmp_path / "qa.json"
    write(qa, dict(frames=48, fps=24, size=[64, 36], flags=[]))

    def entry(**unavailable):
        return dict(
            qa=str(qa),
            continuity=dict(blocked=False, incidents=[]),
            unavailable=unavailable,
        )

    assert continuity.eligible(entry(depth="no weights"), entry(depth="no weights"))
    assert continuity.eligible(entry(depth="no weights"), entry())
    assert not continuity.eligible(entry(), entry(depth="no weights"))


def test_a_pause_does_not_reject_a_take_whose_speech_is_checked(tmp_path):
    def entry(name, flags):
        path = tmp_path / name
        write(path, dict(frames=48, fps=24, size=[64, 36], flags=flags))
        return dict(qa=str(path), continuity=dict(blocked=False, incidents=[]))

    babbling = entry("a.json", [])
    paused = entry("b.json", [["silence", 0.5, 1.6]])
    dark = entry("c.json", [["black", 0.5, 1.6]])
    assert continuity.eligible(babbling, paused, spoken=True)
    assert not continuity.eligible(babbling, paused)
    assert not continuity.eligible(babbling, dark, spoken=True)


@pytest.mark.parametrize("rate,expected", [(24, [10, 11]), (None, [4, 5])])
def test_incident_uses_episode_clock(tmp_path, rate, expected):
    qa = tmp_path / "qa.json"
    write(qa, dict(frames=120, fps=60))
    finding = dict(check="flicker", frames=[0, 60], score=10, evidence="x")
    report, _ = continuity.assess(
        dict(start_frame=240), dict(qa=str(qa), findings=[finding]), None, None, rate
    )
    assert report["incidents"][0]["seconds"] == expected


def test_audit_reads_edited_clip(tmp_path, monkeypatch):
    assert edited(dict(final="a", performance="b")) == "b"
    assert edited(dict(final="a", performance="b", selected="c")) == "c"
    assert edited(dict(review_export="d")) == "d"
    run = "a" * 32
    folder = tmp_path / run
    monkeypatch.setattr(continuity, "environment", lambda: dict(runs=tmp_path))
    unit = dict(id="song", request=None, start_frame=0)
    write(folder / "plan.json", dict(files={}, fps=24, units=[unit]))
    qa = tmp_path / "qa.json"
    write(qa, dict(frames=24, fps=24))
    scene = dict(id="song", final="plain.mp4", performance="lips.mp4", qa=str(qa))
    write(folder / "status.json", dict(status="completed", scenes=[scene]))
    assert Path(continuity.audit(run)["scenes"][0]["path"]).name == "lips.mp4"


def test_image_paths_outside_ascii(tmp_path):
    folder = tmp_path / "сцена"
    folder.mkdir()
    image = np.arange(4 * 6 * 3, dtype=np.uint8).reshape(4, 6, 3)
    assert write_image(folder / "фон.png", image)
    assert np.array_equal(read_image(str(folder / "фон.png")), image)
    depth = image[:, :, 0].astype(np.uint16) * 900
    assert write_image(folder / "глубина.png", depth)
    assert np.array_equal(
        read_image(folder / "глубина.png", cv2.IMREAD_UNCHANGED), depth
    )
    assert read_image(folder / "missing.png") is None
    (folder / "empty.png").touch()
    (folder / "bad.png").write_bytes(b"bad")
    assert read_image(folder / "empty.png") is None
    assert read_image(folder / "bad.png") is None
    assert not write_image(folder / "missing" / "a.png", image)


def test_standing_still_beats_a_blocked_take(tmp_path):
    def entry(name, flags, blocked=False):
        path = tmp_path / name
        write(path, dict(frames=96, fps=24, size=[64, 36], flags=flags))
        return dict(qa=str(path), continuity=dict(blocked=blocked, incidents=[]))

    jumped = entry("a.json", [], blocked=True)
    still = entry("b.json", [["freeze", 3.5, 4.0]])
    assert continuity.eligible(jumped, still)
    assert not continuity.eligible(entry("c.json", []), still)
    assert not continuity.eligible(jumped, entry("d.json", [["freeze", 1.0, 4.0]]))
    assert not continuity.eligible(jumped, entry("e.json", [["av_sync"]]))
