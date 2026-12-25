import wave
from pathlib import Path

import cv2
import numpy as np
import pytest

from video_factory.generation import execute
from video_factory.planner import plan
from video_factory.postprocessing import Cache, media
from video_factory.postprocessing.regions import encode, stabilize
from video_factory.providers import vision
from video_factory.providers.wangp import WanGP
from video_factory.qa.visual import scan
from video_factory.storage import read, write


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("VIDEO_FACTORY_CONFIG", raising=False)
    cv2.imwrite("still.png", np.zeros((96, 160, 3), np.uint8))
    scenes = [
        dict(
            id=name,
            starting_frame=dict(strategy="provided", asset="image"),
            duration_seconds=1,
            actions=[dict(id="go", action="walk", duration_seconds=1)],
            generation=dict(seed=i + 1),
        )
        for i, name in enumerate(["first", "second"])
    ]
    return dict(
        version=4,
        title="Test",
        duration_seconds=2,
        assets=dict(image="still.png"),
        generation=dict(native_audio=False, width=160, height=96),
        scenes=scenes,
    )


def test_samples_and_selective_repair(project):
    with wave.open("quiet.wav", "wb") as f:
        f.setparams((1, 2, 44100, 88200, "NONE", "NONE"))
        f.writeframes(bytes(88200 * 2))
    project["soundtrack"] = dict(file="quiet.wav")
    first, second = project["scenes"]
    first["visual"] = dict(policy="report")
    second.update(previous_frame=True, visual={})
    write("job.json", project)
    assert [u["samples"] for u in plan("job.json")["units"]] == [
        [0, 44100],
        [44100, 88200],
    ]
    calls = []

    class Mock:
        def generate(self, req, folder):
            settings = req["settings"]
            seed = settings["seed"]
            calls.append(seed)
            return media.ff(
                folder / "raw.mp4",
                "-f",
                "lavfi",
                "-i",
                f"color=c={'black' if seed == 1 else 'white'}:s=160x96:r=24",
                "-frames:v",
                settings["video_length"],
                "-c:v",
                "libx264",
            )

    result = execute("job.json", provider=Mock())
    assert any(f["check"] == "boundary" for f in result["scenes"][1]["findings"])
    first["visual"] = dict(
        policy="regions", repairs=[dict(kind="colour", start=0, end=16)]
    )
    write("job.json", project)
    again = execute("job.json", provider=Mock())
    assert calls == [1, 2] and again["scenes"][0]["repairs"][0]["accepted"] is False
    assert again["scenes"][1]["master"] == result["scenes"][1]["master"]


def test_tracked_region_and_camera(project, tmp_path):
    base = media.ff(
        tmp_path / "base.mp4", "-f", "lavfi", "-i", "color=s=160x96:r=24:d=1"
    )
    background = np.random.default_rng(9).integers(0, 100, (96, 160, 3), np.uint8)
    images = [np.roll(background, 8 if i >= 3 else 0, axis=1) for i in range(6)]
    for i, image in enumerate(images):
        image[20:38, 20 + i : 38 + i] = 180 + 10 * (i % 2)
    src = encode(tmp_path / "shot.mp4", base, images, 6)
    cfg = dict(
        static=True,
        tracks=[
            dict(
                id="item",
                box=[20, 20, 18, 18],
                min_score=0.94,
                appearance_asset="still.png",
            )
        ],
    )
    indices, errors = vision.observe(Cache(tmp_path / "cache"), src, 6, cfg)
    report = read(scan(tmp_path, src, 6, dict(id="a", visual=cfg), indices, errors))
    assert {"camera", "appearance"} <= {f["check"] for f in report["findings"]}
    edits = list(stabilize(src, 6, dict(start=0, end=6), [], [], Path(indices["item"])))
    for i, image in enumerate(edits):
        changed = np.any(images[i] != image, axis=2)
        if i:
            assert changed.any()
        changed[20:38, 20 + i : 38 + i] = False
        assert not changed.any()


def test_ripple_rejects_changed_settings(project, tmp_path, monkeypatch):
    client = WanGP(dict(outputs=tmp_path))
    monkeypatch.setattr(client, "stage", lambda x: "@outputs/guide.mp4")

    def validate(name, **kw):
        assert name == "wangp_validate"
        return dict(
            valid=True,
            tasks=[dict(settings=dict(seed=999), inputs=[dict(role="video_guide")])],
        )

    monkeypatch.setattr(client, "call", validate)
    with pytest.raises(ValueError, match="seed"):
        client.submit(
            "video",
            dict(seed=4, image_refs=[], video_guide="guide.mp4"),
            tmp_path,
            "ripple",
        )


def test_budget_and_intervals(project):
    visual = dict(policy="regions", repairs=[dict(kind="colour", start=0, end=25)])
    project["scenes"][0]["visual"] = visual
    write("job.json", project)
    with pytest.raises(ValueError, match="interval"):
        plan("job.json")
    visual.update(attempts=9)
    write("job.json", project)
    with pytest.raises(ValueError, match="attempts"):
        plan("job.json")
