import cv2
import numpy as np
import pytest
from PIL import Image

from video_factory.generation import execute
from video_factory.images import write_image
from video_factory.postprocessing.media import ff
from video_factory.qa.continuity import (
    alternative,
    assess,
    audit,
    boundary,
    incidents,
    sustained,
)
from video_factory.storage import digest, read, write


@pytest.mark.parametrize("fps", [12, 24, 60])
def test_loss_ignores_prop_changes_and_respects_direction(tmp_path, fps):
    env = tmp_path / "env.png"
    Image.new("RGB", (64, 64)).save(env)
    unit = dict(
        visual=dict(static=True, environment_asset=str(env)), intentional=[fps + 2]
    )

    def scan():
        return sustained(
            (
                (i, np.full((64, 64, 3), 255 if i >= fps else 0, dtype=np.uint8))
                for i in range(fps * 2)
            ),
            unit,
            fps,
        )

    assert scan()[0]["frames"] == [fps, 2 * fps]
    unit["camera_moves"] = [[fps, 2 * fps]]
    assert scan() == []
    unit.pop("camera_moves")
    unit["visual"]["cuts"] = [fps]
    assert scan() == []
    unit["visual"]["cuts"] = []
    unit["visual"]["lighting_changes"] = [[fps, 2 * fps]]
    assert scan() == []


def test_regional_cut():
    a = np.zeros((36, 64, 3), np.uint8)
    b = a.copy()
    b[:9, :16] = 100
    assert boundary(a, b, 26)["region_peak"] == 100
    assert boundary(a, b, 50) is None


def test_compaction_and_retry():
    rows = incidents(
        [
            dict(check="loss", frames=[i, i + 1], score=i, evidence=dict(track=t))
            for i in [0, 1, 5]
            for t in ["a", "b"]
        ]
    )
    assert len(rows) == 4 and rows[0]["frames"] == [0, 2]
    req = dict(settings=dict(seed=42), keep_frames=50)
    unit = dict(request=req, continuations=[req])
    candidate = alternative(unit, 1)
    assert candidate["continuations"][0]["settings"]["seed"] != 42
    assert req["settings"]["seed"] == 42
    assert candidate["request"]["keep_frames"] == 50


@pytest.mark.parametrize("success", [True, False])
def test_revisit_and_fresh(tmp_path, monkeypatch, success):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("VIDEO_FACTORY_CONFIG", raising=False)
    Image.new("RGB", (160, 96)).save("still.png")
    scenes = [
        dict(
            id=name,
            duration_seconds=1,
            starting_frame=dict(strategy="provided", asset="still"),
            actions=[dict(id="shot", duration_seconds="remaining", action=name)],
            generation=dict(seed=i + 1),
            visual=dict(static=True, policy="report", environment_asset="still"),
        )
        for i, name in enumerate(["alpha", "beta"])
    ]
    write(
        "job.json",
        dict(
            version=4,
            title="test",
            assets={"still": "still.png"},
            generation=dict(width=160, height=96, native_audio=False),
            duration_seconds=2,
            scenes=scenes,
        ),
    )
    calls = []

    class Fake:
        def generate(self, request, folder):
            settings = request["settings"]
            seed = settings["seed"]
            calls.append(seed)
            source = "color=black:s=160x96:r=24,geq=lum='30+5*mod(N,3)':cb=128:cr=128"
            if seed == 1 or (seed != 2 and not success):
                source += ",negate=enable='gte(n,6)'"
            return ff(
                folder / "raw.mp4",
                "-f",
                "lavfi",
                "-i",
                source,
                "-frames:v",
                settings["video_length"],
                "-c:v",
                "libx264",
            )

    provider = Fake()
    initial = execute("job.json", provider=provider)
    path = tmp_path / "runs" / initial["run_id"] / "status.json"
    checksum = digest(path)
    revisited = execute(
        run_id=initial["run_id"],
        provider=provider,
        revisit=True,
        continuity_policy="strict",
    )
    assert digest(path) == checksum
    assert calls == [1, 2, 104730]
    assert revisited["run_id"] != initial["run_id"]
    assert revisited["scenes"][1]["master"] == initial["scenes"][1]["master"]
    assert [x["eligible"] for x in revisited["scenes"][0]["attempts"]] == [
        False,
        success,
    ]
    assert revisited["status"] == ("completed" if success else "blocked")
    assert ("final" in revisited) == success
    assert ("review_export" in revisited) != success
    assert read(revisited["qa"])["frames"] == 48
    assert audit(revisited["run_id"])["blocking_scenes"] == revisited["blocking_scenes"]

    def hashes():
        return {f: digest(f) for f in (tmp_path / "runs").rglob("*") if f.is_file()}

    before = hashes()
    with monkeypatch.context() as patch:

        def fail(*args, **kwargs):
            pytest.fail("Offline audit contacted the provider")

        patch.setattr("video_factory.providers.wangp.WanGP.call", fail)
        patch.setattr("video_factory.providers.wangp.WanGP.generate", fail)
        review = audit(revisited["run_id"], tmp_path / "report")
        assert review["review"]["shots"] == 2
        evidence = read(tmp_path / "report" / "evidence.json")
        assert len(evidence["seams"]) == 1
        assert evidence["shots"][0]["take"] == int(success)
        assert evidence["shots"][0]["provider"]["opening"]["status"] == "unavailable"
        assert evidence["shots"][0]["provider_frame_zero"] is None
        assert evidence["original"][0]["attempts"] == revisited["scenes"][0]["attempts"]
        assert (tmp_path / "report" / "index.html").is_file()
        with pytest.raises(ValueError, match="outside"):
            audit(revisited["run_id"], path.parent / "review")
        assert before == hashes()
    execute(run_id=revisited["run_id"], provider=provider)
    assert len(calls) == 3
    execute("job.json", provider=provider, fresh=True, continuity_policy="report")
    assert calls[-2:] == [1, 2] and len(calls) == 5
    job = read("job.json")
    job.update(duration_seconds=1, scenes=scenes[:1])
    write("single.json", job)
    initial = execute("single.json", provider=provider)
    result = execute(
        run_id=initial["run_id"],
        provider=provider,
        revisit=True,
        continuity_policy="strict",
    )
    assert calls[5:] == [1, 104730]
    assert result["status"] == ("completed" if success else "blocked")
    assert audit(result["run_id"])["blocking_scenes"] == result["blocking_scenes"]


def test_field_exceptions():
    from video_factory.qa.replay import compare_state

    result = compare_state(
        {"objects": {"cup": "full"}, "position": "left", "camera": "front"},
        {"objects": {"cup": "empty"}, "position": "right", "camera": "rear"},
        {"objects": {"cup": "empty"}, "camera": "rear"},
    )
    assert result["objects.cup"]["result"] == "intentional change"
    assert result["camera"]["result"] == "intentional change"
    assert result["position"]["result"] == "conflict"


def test_cached_opening_and_roles(tmp_path):
    from video_factory.providers.replay import replay

    raw = tmp_path / "raw.mp4"
    raw.write_bytes(b"selected")
    entry = dict(master=str(raw))
    image = tmp_path / "opening.png"
    Image.new("RGB", (40, 30)).save(image)
    sha = digest(image)
    staged = "@outputs/factory-inputs/" + sha + ".png"
    prompt = "<Picture 2>: character - subject. <Picture 3>: environment - place."
    plan = dict(image_refs=[str(image)] * 2, image_prompt_type="S", prompt=prompt)
    clip = dict(opening=dict(prompt="start"), settings=plan)
    video = dict(
        status="saved",
        sha256=digest(raw),
        settings=dict(plan, image_start=staged, image_refs=[staged] * 2),
    )
    write(tmp_path / "video.json", video)
    item = dict(task_id="mcp_abc_1", media_type="image")
    receipt = dict(
        status="saved",
        sha256=sha,
        result=dict(job_id="abc", result=dict(success=True, gallery_items=[item])),
    )
    write(tmp_path / "image.json", receipt)

    def inspect():
        return replay(entry, 0, clip, [], {str(image): sha}, None)

    result = inspect()
    assert result["opening"]["status"] == "verified"
    assert [r["uses"] for r in result["references"]] == [
        ["identity", "appearance"],
        ["set", "lighting"],
    ]
    assert [r["number"] for r in result["references"]] == [2, 3]
    item["task_id"] = "mcp_abcdef_1"
    write(tmp_path / "image.json", receipt)
    assert inspect()["opening"]["status"] == "unavailable"
    item["task_id"] = "mcp_abc_1"
    receipt["result"]["result"]["gallery_items"].append(item)
    write(tmp_path / "image.json", receipt)
    assert inspect()["opening"]["status"] == "ambiguous"
    receipt["result"]["result"]["gallery_items"].pop()
    write(tmp_path / "image.json", dict(receipt, sha256="0" * 64))
    assert inspect()["opening"]["status"] == "ambiguous"
    video["settings"]["prompt"] = "<Picture 1>: character - bad offset."
    write(tmp_path / "video.json", video)
    assert inspect()["references"][0]["role"] == "unknown"


def test_multipart_replay(tmp_path, monkeypatch):
    from video_factory.providers.replay import selected_raw
    from video_factory.qa.replay import Stills, shots

    root = tmp_path / "cache"
    master = root / "stages" / "assembly" / "key" / "take" / "joined.mov"
    paths = [root / f"clip-{i:03d}" / "raw.mp4" for i in (1, 2)]
    write(
        master.parent / "stage.json",
        dict(stage="assembly", inputs=[[str(p) for p in paths]]),
    )
    master.write_bytes(b"edit")
    qa = tmp_path / "qa.json"
    write(qa, dict(fps=12, frames=18, size=[96, 64]))
    entry = dict(master=str(master), qa=str(qa), final=str(master))
    assert selected_raw(entry, 1) == paths[1]
    clip = dict(settings=dict(force_fps=24), keep_frames=24)
    unit = dict(
        id="wide",
        duration_seconds=1.5,
        request=clip,
        continuations=[dict(clip, previous_frame=True, keep_frames=12)],
    )
    monkeypatch.setattr(
        Stills, "sample", lambda self, path, indices: {i: str(i) for i in indices}
    )
    scene = dict(actions=[dict(duration_seconds="remaining", action="move")])
    first, second = shots(dict(files={}), unit, entry, scene, None, Stills(tmp_path))
    assert first["frames"] == [0, 12]
    assert second["frames"] == [12, 18]
    assert second["provider"]["strategy"] == "previous_frame"
    assert second["provider"]["opening"]["status"] == "unavailable"
    assert second["samples"][-1]["frame"] == 17


@pytest.mark.parametrize("kept", [True, False])
def test_shot_must_open_on_its_picture(tmp_path, kept):
    rng = np.random.default_rng(3)
    wanted, other = (
        cv2.resize(rng.integers(0, 255, (9, 16, 3), np.uint8), (320, 180))
        for _ in range(2)
    )
    write_image(tmp_path / "start.png", wanted)
    write_image(tmp_path / "seen.png", wanted if kept else other)
    src = tmp_path / "shot.mp4"
    ff(src, "-loop", "1", "-i", tmp_path / "seen.png", "-t", "0.5", "-r", "24")
    write(tmp_path / "qa.json", dict(frames=12, fps=24, size=[320, 180]))
    unit = dict(request=dict(settings=dict(image_start=str(tmp_path / "start.png"))))
    report, _ = assess(unit, dict(qa=tmp_path / "qa.json"), src, None)
    assert report["blocked"] is not kept
    found = [r["check"] for r in report["incidents"]]
    assert found == ([] if kept else ["opening_lost"])


@pytest.mark.parametrize("zoom", [1.0, 1.2])
def test_a_tripod_shot_may_not_drift(tmp_path, zoom):
    rng = np.random.default_rng(4)
    wall = cv2.resize(rng.integers(0, 255, (54, 96, 3), np.uint8), (768, 432))
    src = tmp_path / "shot.mp4"
    images = tmp_path / "images"
    images.mkdir()
    for i in range(24):
        turn = cv2.getRotationMatrix2D((384, 216), 0, 1 + (zoom - 1) * i / 23)
        frame = cv2.warpAffine(wall, turn, (768, 432))
        # Someone crossing the picture is not a camera move.
        frame[150:350, 20 * i : 20 * i + 150] = 90
        write_image(images / f"{i:02}.png", frame)
    ff(src, "-framerate", "24", "-i", images / "%02d.png")
    write(tmp_path / "qa.json", dict(frames=24, fps=24, size=[768, 432]))
    result = dict(qa=tmp_path / "qa.json")
    report, _ = assess(dict(held_camera=True), result, src, None)
    found = [r["check"] for r in report["incidents"]]
    assert found == ([] if zoom == 1 else ["camera_moved"])
    assert not assess({}, result, src, None)[0]["blocked"]
