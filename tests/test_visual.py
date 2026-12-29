from pathlib import Path

import cv2
import numpy as np
import pytest

from video_factory.audio.master import pcm_hash
from video_factory.generation import execute
from video_factory.planner import plan
from video_factory.postprocessing import Cache, media
from video_factory.postprocessing.regions import blend, encode, stabilize, tracked
from video_factory.providers import ripple, vision
from video_factory.qa.visual import scan
from video_factory.storage import digest, read, write


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("VIDEO_FACTORY_CONFIG", raising=False)
    return tmp_path


def clip(root, images):
    src = media.ff(
        root / "base.mp4",
        "-f",
        "lavfi",
        "-i",
        "color=s=96x64:r=25:d=" + str(len(images) / 25),
        "-f",
        "lavfi",
        "-i",
        "anullsrc=r=48000:cl=stereo",
        "-shortest",
        "-c:v",
        "libx264",
        "-c:a",
        "aac",
        "-t",
        len(images) / 25,
    )
    return encode(root / "input.mp4", src, iter(images), len(images))


def solid(value):
    return np.full((64, 96, 3), value, np.uint8)


def test_observations(root):
    images = [solid(40 if i < 5 else 140) for i in range(7)]
    for i, im in enumerate(images):
        if i != 2:
            im[10:20, 10 + i : 20 + i] = 240
    images[3][30:40, 50:60] = 240
    src = clip(root, images)
    cfg = dict(static=True, tracks=[dict(id="prop", box=[11, 10, 10, 10], frame=1)])
    cache = Cache(root / "cache")
    paths, errors = vision.observe(cache, src, 7, cfg)
    assert not errors
    index = Path(paths["prop"])
    rows = read(index)
    assert rows[0]["boxes"] == [[10, 10, 10, 10]]
    assert not rows[2]["boxes"] and rows[4]["status"] == "detected"
    assert len(rows[3]["boxes"]) == 2
    unit = dict(id="demo", visual=cfg, boundaries=[5])
    report = read(scan(root, src, 7, unit, paths, errors))
    assert {"tracking_loss", "duplicate", "background", "boundary", "exposure"} <= {
        x["check"] for x in report["findings"]
    }
    assert all(
        x["frames"][1] >= 6 for x in report["findings"] if x["check"] == "background"
    )
    cfg["cuts"] = [5]
    assert not any(
        x["check"] in {"boundary", "background"}
        for x in read(scan(root, src, 7, unit, paths, errors))["findings"]
    )
    cfg.pop("cuts")
    (index.parent / "0.png").write_bytes(b"corrupt")
    assert vision.observe(cache, src, 7, cfg)[0] != paths


def test_mask_and_depth(root):
    im = solid(50)
    mask = np.zeros((16, 16), np.uint8)
    mask[4:12, 4:12] = 255
    blend(im, [8, 8, 16, 16], solid(220)[:16, :16], mask, np.ones_like(mask))
    assert np.all(im[:12] == 50) and im[16, 16, 0] > im[12, 12, 0] > 50
    for i in range(3):
        np.save(root / f"{i}.npy", np.array([[i, i + 1.0]]))
    rows = vision.normalize(root, 3, [2])
    assert rows[0]["range"] == [0, 2] and rows[2]["range"] == [2, 3]
    assert cv2.imread("0.png", -1)[0, 1] == cv2.imread("1.png", -1)[0, 0]


def test_low_score(root, monkeypatch):
    src = clip(root, [solid(100)] * 3)

    def fake(folder, *args):
        write(folder / "score.json", 0.2)
        np.save(folder / "1.npy", np.full((64, 96), 255, np.uint8))

    monkeypatch.setattr(vision, "infer", fake)
    rows = read(vision.analyze(root, src, 3, dict(frame=1, label="head"), [], []))
    assert [r["status"] for r in rows] == ["unobserved", "lost", "unobserved"]
    assert all(not row["boxes"] for row in rows)
    assert vision.observe(Cache(root / "cache"), src, 3, dict(depth=True))[1]


def test_moving_face(root):
    template = np.random.default_rng(1).integers(0, 255, (32, 32, 3), np.uint8)
    images = [solid(20) for _ in range(6)]
    for i, image in enumerate(images):
        image[8:40, 10 + i : 42 + i] = template
    src = clip(root, images)
    assert [i for i, _ in vision.frames(src, 4, -1, -1)] == [4, 3, 2, 1, 0]

    def render(guide):
        def edited():
            for _, image in vision.frames(guide, 0, 6, 1):
                image[18:26, 10:22] = 255
                yield image

        return encode(root / "edited.mp4", guide, edited(), 6, audio=False)

    dst = tracked(root, src, [10, 8, 32, 32], [20, 26, 12, 8], 0, 0.24, 32, render)
    assert dst.name == "tracked.mp4"
    for i, image in vision.frames(dst, 0, 6, 1):
        diff = np.any(image != images[i], axis=2)
        assert diff.sum() > 0
        diff[26:34, 20 + i : 32 + i] = False
        assert not diff.any()
    sub = root / "loss"
    sub.mkdir()
    lost = clip(sub, [*images[:3], solid(20), *images[4:]])
    out = tracked(
        sub,
        lost,
        [10, 8, 32, 32],
        [20, 26, 12, 8],
        0,
        0.24,
        32,
        lambda _: pytest.fail(),
    )
    assert digest(out) == digest(lost) and read(sub / "warning.json")["score"] == 0


def test_ripple(root):
    src = clip(root, [solid(i * 10) for i in range(12)])
    cv2.imwrite("still.png", solid(230))

    class Provider:
        def submit(self, kind, settings, folder, mode):
            assert mode == "ripple" and settings["video_length"] == 17
            guide = Path(settings["video_guide"])
            assert [int(x[0, 0, 0]) for _, x in vision.frames(guide, 0, 17, 1)] == [
                230,
                *range(10, 100, 10),
                *([90] * 7),
            ]
            return guide

    out = ripple.repair(
        root,
        src,
        12,
        dict(start=1, end=10, seed=2, reference="still.png"),
        dict(offset=1),
        Provider(),
    )
    assert [int(x[0, 0, 0]) for _, x in vision.frames(out, 0, 12, 1)] == list(
        range(0, 120, 10)
    )
    assert pcm_hash(src) == pcm_hash(out) and media.info(src)[:4] == media.info(out)[:4]
    for n, offset in [(481, 1), (0, 0), (3, 2)]:
        with pytest.raises(ValueError):
            ripple.length(n, offset)
    with pytest.raises(ValueError):
        ripple.profile()


def test_policy(root):
    images = [solid(80 + 24 * (i % 2)) for i in range(25)]
    src = clip(root, images)
    rule = dict(kind="colour", start=0, end=25, strength=0.8, smoothing=2)
    protected = list(stabilize(src, 25, rule, [10], [[4, 7]]))
    assert all(np.array_equal(images[i], protected[i]) for i in [4, 5, 6, 7, 10])
    scene = dict(
        id="shot",
        duration_seconds=1,
        finish=dict(source=src.name, mix=dict(native=1)),
        visual=dict(policy="failed", repairs=[rule, rule]),
    )
    doc = dict(version=4, title="Test", duration_seconds=1, scenes=[scene])
    write("job.json", doc)
    result = execute("job.json")
    assert len(result["repairs"]) == 1
    decision = result["repairs"][0]
    assert decision["accepted"], decision
    assert decision["flicker"][1] < decision["flicker"][0]
    assert pcm_hash(result["final"]) == pcm_hash(result["original"])
    assert execute(run_id=result["run_id"])["final"] == result["final"]
    scene["visual"].update(policy="regions", repairs=[dict(rule, strength=0)])
    write("job.json", doc)
    rejected = execute("job.json")
    assert (
        rejected["original"] == rejected["final"]
        and not rejected["repairs"][0]["accepted"]
    )


def test_bible(root):
    for i, name in enumerate(["head", "place", "prop"]):
        cv2.imwrite(name + ".png", solid(40 + i))
    doc = dict(
        version=4,
        title="Test",
        duration_seconds=41,
        assets={n: n + ".png" for n in ["head", "place", "prop"]},
        characters=dict(A=dict(reference_assets=["head"])),
        generation=dict(seed=1),
        bible=dict(
            locations=dict(room=dict(description="lobby", reference_assets=["place"])),
            objects=dict(bag=dict(description="red", reference_assets=["prop"])),
            initial=dict(
                location="room", wardrobe=dict(A="hat"), objects=dict(bag="floor")
            ),
        ),
        scenes=[
            dict(
                id=str(i),
                starting_frame=dict(strategy="reference_only"),
                duration_seconds=d,
                actions=[dict(id="a", action="walk", duration_seconds=d)],
            )
            for i, d in enumerate([40, 1])
        ],
    )
    doc["scenes"][0]["actions"][0]["transitions"] = {
        "bag": {"from": "floor", "to": "table"}
    }
    doc["scenes"][1].update(previous_frame=True, state=dict(wardrobe=dict(A="cap")))
    write("story.json", doc)
    first, last = plan("story.json")["units"]
    assert last["expected"]["start"]["objects"] == {"bag": "table"}
    assert "cap" in last["request"]["settings"]["prompt"]
    assert first["continuations"]
    for clip in [first["request"], *first["continuations"], last["request"]]:
        assert [Path(p).stem for p in clip["settings"]["image_refs"]] == [
            "head",
            "place",
            "prop",
        ]
    cv2.imwrite("place.png", solid(99))
    assert first["request"] != plan("story.json")["units"][0]["request"]
    doc["scenes"][0]["state"] = dict(location="unknown")
    write("story.json", doc)
    with pytest.raises(ValueError):
        plan("story.json")


def test_mock_mask_follow_and_depth(root, monkeypatch):
    src = clip(root, [solid(40)] * 5)

    def fake(folder, src, count, track, files):
        if track:
            write(folder / "score.json", 0.94)
        for i in range(count):
            if track:
                mask = np.zeros((64, 96), np.uint8)
                mask[10:18, i + 2 : i + 10] = 255 if i != 4 else 150
                np.save(folder / f"{i}.npy", mask)
            else:
                np.save(folder / f"{i}.npy", np.array([[i, i + 2]], np.float32))

    monkeypatch.setattr(vision, "infer", fake)
    rows = read(
        vision.analyze(
            root, src, 5, dict(frame=2, label="prop", matanyone=True), [], []
        )
    )
    assert [r["boxes"][0][0] for r in rows[:4]] == [2, 3, 4, 5]
    assert rows[-1]["status"] == "lost" and rows[-1]["boxes"] == []
    depth = read(vision.analyze(root, src, 5, None, [], []))
    assert all(row["range"] == [0, 6] for row in depth)


def test_reject_changed_pose(root):
    rng = np.random.default_rng(17)
    image = solid(20)
    image[8:40, 10:42] = rng.integers(0, 255, (32, 32, 3), np.uint8)
    src = clip(root, [image] * 6)

    def render(guide):
        return encode(
            root / "detached.mp4", guide, [solid(210)[:32, :32]] * 6, 6, audio=False
        )

    out = tracked(root, src, [10, 8, 32, 32], [20, 26, 12, 8], 0, 0.24, 32, render)
    assert digest(out) == digest(src)
    assert read(root / "warning.json")["check"] == "facial_alignment"


@pytest.mark.parametrize("mode", ["singing", "post"])
def test_tracked_infinite_talk_routes(root, monkeypatch, mode):
    from video_factory import postprocessing
    from video_factory.postprocessing import patch, singing

    face = np.random.default_rng(10).integers(0, 255, (32, 32, 3), np.uint8)
    images = [solid(15) for _ in range(6)]
    for i, im in enumerate(images):
        im[8:40, 10 + i : 42 + i] = face
    src = clip(root, images)
    wav = media.ff(
        root / "quiet.wav",
        "-f",
        "lavfi",
        "-i",
        "anullsrc=r=48000:cl=mono",
        "-t",
        "0.24",
    )
    lip = dict(
        seed=1, prompt="speech", tracked=True, face=[10, 8, 32], mouth=[20, 26, 12, 8]
    )
    calls = []

    def fake(folder, s, video):
        calls.append(s)
        return s["video_guide"]

    monkeypatch.setattr(postprocessing, "generate", fake)
    if mode == "singing":
        result = singing.perform(root, src, wav, lip)
    else:
        line = dict(roi=lip["mouth"], tracked_face=[10, 8, 32, 32], start=0, end=0.24)
        result = patch(root, src, wav, line, dict(seed=1, prompt="talk"))
    assert calls[0]["video_prompt_type"] == "GUV"
    assert result.name == "tracked.mp4" and len(read(root / "track.json")["boxes"]) == 6
