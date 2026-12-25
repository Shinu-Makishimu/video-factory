from pathlib import Path

import cv2
import numpy as np
import pytest
from test_visual import clip, solid

from video_factory.audio.master import pcm_hash
from video_factory.generation import execute
from video_factory.planner.temporal import group, map_range, plate_loss, timeline
from video_factory.postprocessing import temporal
from video_factory.qa.temporal import check_mask, compare
from video_factory.storage import digest, read, write


def test_repeated_trim():
    edits = timeline(
        [
            dict(id="a", frames=12, source_start_frame=5),
            dict(id="a", frames=10, source_start_frame=3, start_frame=12),
        ],
        22,
    )
    assert map_range(edits[0], 3, 6) == [8, 11]
    assert map_range(edits[1], 17, 20) == [8, 11]
    with pytest.raises(ValueError):
        map_range(edits[0], 11, 13)
    with pytest.raises(ValueError):
        timeline([dict(id="a", start_frame=2)], 4)


def test_group():
    items = [
        dict(check="tracking_loss", evidence=dict(track=name), frames=[i, i + 1])
        for name in ("a", "b")
        for i in (0, 1, 4)
    ]
    assert [r["frames"] for r in group(items)] == [[0, 2], [4, 5]] * 2


def test_mask_and_seam():
    mask = np.zeros((64, 96), np.uint8)
    mask[5:9] = 255
    y = solid(40)
    y[5:9] = 20
    check_mask(solid(40), y, mask)
    y[4] = 20
    with pytest.raises(ValueError, match="outside"):
        check_mask(solid(40), y, mask)
    still = np.zeros((32, 32), "f")
    with pytest.raises(ValueError, match="seam"):
        compare({0: still, 1: still}, {0: still, 1: still + 50}, {1})


@pytest.mark.parametrize("fps", [12, 24, 30])
def test_moving_foreground(monkeypatch, tmp_path, fps):
    rng = np.random.default_rng(44)
    plate = solid(40)
    plate[32:] = 180
    plate += rng.integers(0, 40, plate.shape, np.uint8)
    path = str(tmp_path / "ref.png")
    cv2.imwrite(path, plate)
    cfg = dict(static=True, environment_asset=path, sha256=digest(path))

    def stream(*args):
        for i in range(2 * fps):
            x = i % 20 + 20
            frame = plate.copy() if i < fps else solid(150)
            frame[20:44, x : x + 18] = [200, 20, 10]
            yield i, frame

    monkeypatch.setattr("video_factory.planner.temporal.frames", stream)
    unit = dict(visual=cfg)
    assert plate_loss("", unit, fps * 2, fps)["frames"] == [fps, fps * 2]
    for k in ("camera_moves", "intentional"):
        assert plate_loss("", dict(unit, **{k: [fps]}), fps * 2, fps) is None
    cfg["lighting_changes"] = [[fps, 2 * fps]]
    assert plate_loss("", unit, fps * 2, fps) is None
    for i, frame in stream():
        if i >= fps:
            corrected, mask = temporal.composite(frame, plate)
            check_mask(frame, corrected, mask)
            assert np.array_equal(corrected[:10], plate[:10])
            assert np.array_equal(corrected[25, i % 20 + 24], frame[25, i % 20 + 24])


@pytest.fixture
def pulse(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("VIDEO_FACTORY_CONFIG", raising=False)
    images = []
    for i in range(25):
        frame = solid(80)
        frame[10:35, 10 + i : 25 + i] = 145
        if i == 12:
            frame += 24
        images.append(frame)
    src = clip(tmp_path, images)
    scene = dict(
        id="shot",
        duration_seconds=1,
        finish=dict(source=src.name, mix=dict(native=1)),
        visual=dict(policy="report"),
    )
    write("job.json", dict(version=4, title="Test", duration_seconds=1, scenes=[scene]))
    return execute("job.json")


def test_preview_and_cache(pulse, monkeypatch):
    before = digest(pulse["final"])
    monkeypatch.setattr(
        "video_factory.generation.generate_scene",
        lambda *a: pytest.fail("provider submission"),
    )

    def run(policy):
        return temporal.repair(pulse["run_id"], policy)

    report = run("report")
    assert report["attempted"] == 0 and report["planned"] == 1
    result = run("preview")
    assert result["attempted"] == 1 and "preview" in result, result
    assert result["accepted"] == 0 and run("preview")["cached"]
    assert pcm_hash(result["preview"]) == pcm_hash(pulse["final"])
    assert digest(pulse["final"]) == before
    from video_factory.assembly.review import review_repair

    key = result["key"][:16]
    blind = review_repair(pulse["run_id"], key)
    assert len(list(Path(blind["clips"]).glob("*.mp4"))) == 2
    assert (
        review_repair(pulse["run_id"], key, "neither", "Synthetic rejection")[
            "rejected"
        ]
        == 1
    )
    preferred = read(Path(result["folder"]) / "blind-key.json")["preview"]
    assert (
        review_repair(pulse["run_id"], key, preferred, "Synthetic selection")[
            "selected"
        ]
        == result["preview"]
    )
    path = Path(pulse["visual_qa"])
    write(path, {})
    with pytest.raises(ValueError, match="Stale"):
        run("report")


def test_rollback(pulse, monkeypatch):
    calls = []

    def fail(*args):
        calls.append(1)
        raise ValueError("lost alignment")

    monkeypatch.setattr(temporal, "attempt", fail)
    for _ in range(2):
        result = temporal.repair(pulse["run_id"], "preview")
        assert result["selected"] == pulse["final"] and result["rejected"] == 1
        assert any(
            r["reason"] == "lost alignment"
            for r in read(Path(result["folder"]) / "decisions.json")
        )
    assert calls == [1]


def test_bidirectional_reconstruction_and_cut():
    image = np.random.default_rng(2).integers(50, 195, (64, 96, 3), np.uint8)
    reconstructed, mask, stats = temporal.bridge(
        image, solid(0), image, 0.5, "interpolate"
    )
    assert np.mean(cv2.absdiff(reconstructed, image)) < 2
    assert mask.all() and stats["confidence"] > 0.9
    with pytest.raises(ValueError):
        temporal.bridge(image, solid(0), solid(225), 0.5, "interpolate")


def test_low_confidence_occlusion():
    with pytest.raises(ValueError, match="screen separation"):
        temporal.composite(solid(120), solid(0))


def test_reject_unavailable_run():
    with pytest.raises(ValueError, match="Invalid"):
        temporal.repair("../invalid", "preview")
