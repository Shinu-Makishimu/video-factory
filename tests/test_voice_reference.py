import subprocess
import wave
from types import SimpleNamespace

import pytest
from PIL import Image

from video_factory.generation import media_key
from video_factory.planner import plan
from video_factory.providers.h3 import (
    AUDIO_GUIDES,
    check_resolved,
    preflight,
    whole_prompt,
)
from video_factory.providers.wangp import WanGP
from video_factory.revisions.planning import inputs
from video_factory.storage import digest, write


def sample(path, frames=32000, value=1):
    with wave.open(str(path), "wb") as stream:
        stream.setparams((1, 2, 16000, 0, "NONE", ""))
        stream.writeframes(bytes([value, 0]) * frames)


def scenario(root, speakers="ba", cast="ab", pictures=2):
    for n, name in enumerate(cast, 1):
        sample(root / f"{name}.wav", value=n)
    assets = {f"p{i}": f"{i}.png" for i in range(pictures)}
    for file in assets.values():
        Image.new("RGB", (64, 64)).save(root / file)
    scene = dict(
        id="one",
        duration_seconds=6,
        starting_frame=dict(strategy="reference_only"),
        references=[dict(asset=k, role="character", description=k) for k in assets],
        actions=[dict(id="wait", action="Both wait.", duration_seconds=6)],
        dialogue=[
            dict(speaker=k, language="English", text=f"Line {i}.")
            for i, k in enumerate(speakers)
        ],
    )
    return dict(
        version=4,
        title="Test",
        duration_seconds=6,
        assets=assets,
        generation=dict(seed=1),
        scenes=[scene],
        characters={k: dict(appearance=k, voice_reference=f"{k}.wav") for k in cast},
    )


def build(root, doc):
    path = root / "scene.json"
    write(path, doc)
    return plan(path)


def test_order_and_reuse(tmp_path):
    doc = scenario(tmp_path, "bab", "abcd", 3)
    doc["duration_seconds"] = 12
    first = doc["scenes"][0]
    doc["scenes"].append(
        dict(
            first,
            id="two",
            dialogue=first["dialogue"][1:] + [dict(first["dialogue"][0], speaker="c")],
        )
    )
    snap = build(tmp_path, doc)
    a, b = [u["request"]["settings"] for u in snap["units"]]
    assert a["audio_prompt_type"] == "AB" and b["audio_prompt_type"] == "ABD"
    assert a["audio_guide"] == b["audio_guide2"] == str(tmp_path / "b.wav")
    assert a["audio_guide2"] == b["audio_guide"] == str(tmp_path / "a.wav")
    assert b["audio_guide3"] == str(tmp_path / "c.wav")
    assert str(tmp_path / "d.wav") not in snap["files"]
    for key in AUDIO_GUIDES:
        assert snap["files"][b[key]] == digest(b[key])
    prompt = a["prompt"]
    assert prompt.startswith(
        "subject_definitions:\n<Audio 1> supplies only the voice timbre for b (S1)"
    )
    assert "<Audio 2> supplies only the voice timbre for a (S2)" in prompt
    assert "Never copy the sample's words." in prompt
    assert prompt.count("(S1) <d>[English]") == 2
    assert "<Audio 2>, (S2) <d>[English] Line 1.</d>" in prompt


def test_split(tmp_path):
    doc = scenario(tmp_path, "abcd", "abcd")
    scene = doc["scenes"][0]
    doc["duration_seconds"] = scene["duration_seconds"] = 36
    scene["actions"] = []
    for line in scene["dialogue"]:
        name = line["speaker"]
        line["action_id"] = name
        scene["actions"].append(dict(id=name, action="Turn.", duration_seconds=9))
    scene["dialogue"].reverse()
    unit = build(tmp_path, doc)["units"][0]
    a, b = [c["settings"] for c in (unit["request"], *unit["continuations"])]
    assert [
        a["audio_guide"],
        a["audio_guide2"],
        b["audio_guide"],
        b["audio_guide2"],
    ] == [str(tmp_path / f"{k}.wav") for k in "abcd"]
    assert b["prompt"].startswith("subject_definitions:")
    assert "[Shot 1] Continue from <Picture 1>" in b["prompt"]
    assert "Line 0." not in b["prompt"]


@pytest.mark.parametrize("frames", [31999, 240001, 0])
def test_duration(tmp_path, frames):
    doc = scenario(tmp_path)
    sample(tmp_path / "a.wav", frames)
    with pytest.raises(ValueError, match="voice_reference"):
        build(tmp_path, doc)


@pytest.mark.parametrize("file", ["broken.wav", "sample.flac", "absolute"])
def test_bad_input(tmp_path, file):
    doc = scenario(tmp_path)
    (tmp_path / file).write_bytes(b"invalid")
    doc["characters"]["a"]["voice_reference"] = (
        str(tmp_path / "a.wav") if file == "absolute" else file
    )
    with pytest.raises(ValueError, match="voice_reference"):
        build(tmp_path, doc)


def test_mislabeled(tmp_path):
    doc = scenario(tmp_path)
    (tmp_path / "a.wav").rename(tmp_path / "a.mp3")
    doc["characters"]["a"]["voice_reference"] = "a.mp3"
    with pytest.raises(ValueError, match="voice_reference"):
        build(tmp_path, doc)


def test_mp3(tmp_path):
    doc = scenario(tmp_path)
    sample(tmp_path / "a.wav", 240000)
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(tmp_path / "b.wav"),
            str(tmp_path / "b.mp3"),
        ],
        check=True,
    )
    doc["characters"]["b"]["voice_reference"] = "b.mp3"
    assert str(tmp_path / "b.mp3") in build(tmp_path, doc)["files"]


def test_limits(tmp_path):
    doc = scenario(tmp_path, "abcd", "abcd", 1)
    scene = doc["scenes"][0]
    with pytest.raises(ValueError, match="at most 3"):
        build(tmp_path, doc)
    scene.update(
        starting_frame=dict(strategy="provided", asset="p0"),
        ending_frame=dict(asset="p0"),
        dialogue=scene["dialogue"][:2],
    )
    with pytest.raises(ValueError, match="start and end"):
        build(tmp_path, doc)


def test_content(tmp_path, monkeypatch):
    monkeypatch.setattr("video_factory.generation.environment", lambda: {})
    doc = scenario(tmp_path, "a")

    def keys():
        snap = build(tmp_path, doc)
        unit = snap["units"][0]
        cache = SimpleNamespace(version="1", versions={})
        return media_key(unit, unit["request"], cache, 0), inputs(snap, unit)

    original = keys()
    path = tmp_path / "renamed.wav"
    (tmp_path / "a.wav").rename(path)
    doc["characters"]["a"]["voice_reference"] = path.name
    assert keys() == original
    request = build(tmp_path, doc)["units"][0]["request"]
    settings = request["settings"]
    assert settings["audio_prompt_type"] == "A"
    check_resolved(request, settings)
    with pytest.raises(ValueError, match="audio"):
        check_resolved(request, dict(settings, audio_guide=str(tmp_path / "b.wav")))
    guide = settings.pop("audio_guide")
    with pytest.raises(ValueError, match="audio"):
        check_resolved(request, settings)
    settings["audio_guide"] = guide
    sample(path, value=4)
    with pytest.raises(ValueError, match="audio"):
        check_resolved(request, settings)
    assert all(x != y for x, y in zip(original, keys()))


def test_silent(tmp_path):
    doc = scenario(tmp_path, "")
    with_voices = build(tmp_path, doc)
    for character in doc["characters"].values():
        del character["voice_reference"]
    legacy = build(tmp_path, doc)
    assert with_voices["files"] == legacy["files"]
    assert with_voices["units"] == legacy["units"]


def test_staging_and_preflight(tmp_path, monkeypatch):
    request = build(tmp_path, scenario(tmp_path))["units"][0]["request"]
    settings = request["settings"].copy()
    provider = WanGP(dict(outputs=tmp_path))

    def validate(name, settings, detail):
        assert name == "wangp_validate"
        effective = settings.copy()
        records = [dict(role="image_refs") for _ in settings["image_refs"]]
        for key in AUDIO_GUIDES[:2]:
            path = tmp_path / "factory-inputs" / (request["audio_sha256"][key] + ".wav")
            assert settings[key] == "@outputs/factory-inputs/" + path.name
            assert digest(path) == path.stem
            effective[key] = str(path)
            records.append(dict(role=key, path=str(path)))
        task = dict(
            settings=effective,
            inputs=records,
            window_plan=dict(total_frames=settings["video_length"], windows=[{}]),
        )
        report = dict(valid=True, tasks=[task])
        preflight(report, settings, "continuous", tmp_path)
        for key in ("audio_prompt_type", "audio_guide", "audio_guide2"):
            old = effective.pop(key)
            with pytest.raises(ValueError, match=key):
                preflight(report, settings, "continuous", tmp_path)
            effective[key] = old
        records[-1]["path"] = records[-2]["path"]
        with pytest.raises(ValueError, match="audio_guide2"):
            preflight(report, settings, "continuous", tmp_path)
        records[-1]["path"] = str(path)
        original = path.read_bytes()
        sample(path, value=7)
        with pytest.raises(ValueError, match="staged audio"):
            preflight(report, settings, "continuous", tmp_path)
        path.write_bytes(original)
        records.pop()
        return report

    monkeypatch.setattr(provider, "call", validate)
    with pytest.raises(ValueError, match="audio_guide2"):
        provider.submit("video", settings, tmp_path, "continuous")


def test_prompt_reaches_the_provider_whole(tmp_path):
    settings = build(tmp_path, scenario(tmp_path))["units"][0]["request"]["settings"]
    assert "\n" in settings["prompt"]
    whole_prompt(settings)
    with pytest.raises(ValueError, match="first line"):
        whole_prompt(dict(settings, multi_prompts_gen_type="W"))
