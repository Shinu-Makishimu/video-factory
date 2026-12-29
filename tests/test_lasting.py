import cv2
import numpy as np
import pytest

from video_factory.generation import guarded
from video_factory.qa.continuity import assess
from video_factory.storage import read, write


def take(tmp_path, kind):
    path = tmp_path / (kind + ".avi")
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 20, (384, 216))
    rng = np.random.default_rng(12)
    for i in range(41):
        frame = np.full((216, 384, 3), 155, np.uint8)
        if i < 20 or kind == "returns":
            cv2.circle(frame, (192, 120), 19, (35, 35, 35), -1)
        elif kind == "replacement":
            frame[98:142, 186:198] = 230
        if kind == "flash" and 14 <= i <= 26:
            frame[:] = 245
        if kind not in ("no_cover", "flash"):
            left = 16 * i - 170
            if kind == "stops":
                left = min(left, 150)
            cv2.rectangle(frame, (left, 40), (left + 84, 180), (240, 240, 240), -1)
        if (kind == "moving_start" and i == 1) or (kind == "moving_end" and i == 39):
            frame[:, 150:230] = 240
        if kind == "returns" and i >= 20:
            frame = cv2.GaussianBlur(frame, (7, 7), 1.5)
            noise = rng.normal(0, 6, frame.shape)
            frame = np.clip(frame + noise + [12, -6, 9], 0, 255).astype(np.uint8)
        writer.write(frame)
    writer.release()
    return path


@pytest.fixture
def entry(tmp_path):
    qa = tmp_path / "qa.json"
    write(qa, dict(frames=41, fps=20, size=[384, 216], flags=[]))
    return dict(qa=str(qa))


@pytest.mark.parametrize(
    "kind",
    [
        "returns",
        "no_cover",
        "stops",
        "replacement",
        "lost",
        "flash",
        "moving_start",
        "moving_end",
    ],
)
def test_passage(tmp_path, entry, kind):
    unit = dict(held_camera=True, lasting="strict", start_frame=40)
    report, _ = assess(unit, entry, take(tmp_path, kind), None)
    assert report["blocked"] == (kind == "lost")
    if kind not in ("replacement", "lost"):
        assert not report["incidents"]
        return
    row = report["incidents"][0]
    assert row["check"] == "set_changed" and row["peak"] > 0
    x, y, w, h = row["box"]
    assert x <= 192 < x + w and y <= 120 < y + h
    start, end = row["frames"]
    assert 15 <= start <= 22 and end == 41
    assert row["seconds"] == [2 + start / 20, 4.05]


@pytest.mark.parametrize("policy", ["review", "strict"])
def test_attempt(tmp_path, entry, policy):
    unit = dict(
        id="test", held_camera=True, lasting=policy, request=dict(settings=dict(seed=1))
    )
    snapshot = dict(units=[unit], continuity=dict(mode="strict", limit=1))

    def render(current, attempt):
        return take(tmp_path, "returns" if attempt else "lost"), entry.copy()

    _, selected, _ = guarded(snapshot, unit, render, None, {}, tmp_path / "status.json")
    attempts = read(tmp_path / "attempts/0.json")
    assert attempts == selected["attempts"]
    assert attempts[0]["report"]["lasting"] == policy
    assert attempts[0]["report"]["incidents"][0]["severity"] == (
        "blocking" if policy == "strict" else "review"
    )
    assert [a["eligible"] for a in attempts] == (
        [False, True] if policy == "strict" else [True]
    )


def test_skip(tmp_path, entry):
    src = take(tmp_path, "lost")
    unit = dict(held_camera=True, lasting="strict")
    for change in (
        dict(camera_moves=[[3, 7]]),
        dict(visual=dict(lighting_changes=[[2, 5]])),
    ):
        report, _ = assess(dict(unit, **change), entry, src, None)
        assert report["lasting"] is None and not report["incidents"]
