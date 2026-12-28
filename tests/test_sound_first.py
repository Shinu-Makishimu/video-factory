import json
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pytest
from test_voice_reference import build, scenario

from video_factory import generation
from video_factory.generation import sound
from video_factory.postprocessing.media import ff
from video_factory.providers import UncertainJob
from video_factory.providers.h3 import check_resolved, preflight
from video_factory.providers.replay import replay
from video_factory.qa import continuity, semantic, speech
from video_factory.storage import digest, write


@pytest.fixture
def doc(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("VIDEO_FACTORY_CONFIG", raising=False)
    write("factory.local.json", dict(runs="r"))
    data = scenario(tmp_path, "ab")
    data["characters"]["a"]["reference_assets"] = ["p0"]
    data["generation"].update(dialogue="sound_first", width=320, height=192)
    scene = data["scenes"][0]
    scene.update(prompt_format="sections", speech_direction=True)
    scene["actions"] = []
    for line in scene["dialogue"]:
        line["action_id"] = line["speaker"]
        scene["actions"].append(
            dict(id=line["speaker"], action="Wait", duration_seconds=3)
        )
    return data


def test_plan(doc, tmp_path):
    scene = doc["scenes"][0]
    doc["duration_seconds"] = 18
    doc["scenes"].extend(
        [
            dict(scene, id="two", dialogue=[]),
            dict(scene, id="three", speech_check="allow_extra"),
        ]
    )
    enabled = build(tmp_path, doc)["units"]
    request = enabled[0]["request"]
    options = request["sound_first"]
    assert options["limit"] == 6
    assert enabled[0]["speech_check"] == "script"
    prompt = options["prompt"]
    for forbidden in ("<Audio", "<d>", "quoted", "audio reference", "Line 0", "Line 1"):
        assert forbidden not in prompt
    assert prompt.count("is speaking") == 1
    assert "only if the design has a mouth" in prompt
    assert "b (S2), natural, is heard off screen" in prompt
    del doc["generation"]["dialogue"]
    old = build(tmp_path, doc)["units"]
    assert json.dumps(enabled[1:]).encode() == json.dumps(old[1:]).encode()
    assert request["settings"] == old[0]["request"]["settings"]
    assert request != old[0]["request"]


@pytest.mark.parametrize(
    "change",
    [
        dict(dialogue="invalid"),
        dict(draft_limit=0),
        dict(mode="segmented"),
        dict(mode="sliding_window"),
    ],
)
def test_invalid(doc, tmp_path, change):
    doc["generation"].update(change)
    with pytest.raises(ValueError, match="sound_first|draft_limit"):
        build(tmp_path, doc)


def test_audio_contract(tmp_path, doc):
    request = build(tmp_path, doc)["units"][0]["request"]
    guide = str(tmp_path / "a.wav")
    choice = dict(guide=guide, sha256=digest(guide), fallback=False)
    take = sound.bind(request, choice)
    s = take["settings"]
    check_resolved(take, s)
    inputs = [dict(role="image_refs") for _ in s["image_refs"]] + [
        dict(role="audio_guide", path=guide)
    ]

    def validate(settings):
        task = dict(
            settings=settings,
            inputs=inputs,
            window_plan=dict(total_frames=s["video_length"], windows=[{}]),
        )
        preflight(dict(tasks=[task]), settings, "continuous")

    validate(s)
    for change in (
        dict(audio_guide2=guide),
        dict(audio_prompt_type="AX"),
        dict(audio_guide=None),
    ):
        with pytest.raises(ValueError):
            validate(dict(s, **change))
        with pytest.raises(ValueError):
            check_resolved(take, dict(s, **change))
    with pytest.raises(ValueError):
        check_resolved(take, dict(s, prompt="changed"))
    raw = tmp_path / "raw.mp4"
    raw.touch()
    actual = dict(s, audio_guide="@outputs/factory-inputs/" + digest(guide) + ".wav")

    def inspect():
        write(
            tmp_path / "video.json",
            dict(status="saved", sha256=digest(raw), settings=actual),
        )
        return replay(
            dict(master=str(raw), sound_first=choice), 0, request, [], {}, None
        )

    row = inspect()
    assert row["planned_prompt_sha256"] == row["prompt_sha256"]
    assert row["audio"]["matches_plan"]
    actual["prompt"] = "changed"
    actual["audio_prompt_type"] = "A"
    row = inspect()
    assert row["planned_prompt_sha256"] != row["prompt_sha256"]
    assert not row["audio"]["matches_plan"]
    Path(guide).write_bytes(b"changed")
    with pytest.raises(ValueError):
        check_resolved(take, s)


class Fake:
    def __init__(self):
        self.calls = []

    def generate(self, request, folder):
        s = request["settings"]
        self.calls.append(s)
        check_resolved(request, s)
        track = (
            ["-i", s["audio_guide"]]
            if s["audio_prompt_type"] == "AS"
            else ["-f", "lavfi", "-i", "anoisesrc=seed=3:duration=6.6:amplitude=0.1"]
        )
        return ff(
            folder / "raw.mp4",
            "-f",
            "lavfi",
            "-i",
            f"color=size={s['resolution']}:rate=24",
            *track,
            "-frames:v",
            s["video_length"],
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-c:a",
            "alac",
            "-ac",
            2,
        )


def grade(passed):
    return dict(
        failed_must=int(not passed),
        failed_prefer=0,
        passed=passed,
        unavailable=None,
        observations=[1],
    )


def test_retake_and_resume(doc, tmp_path, monkeypatch):
    doc["scenes"][0]["checks"] = [{"ask": "Visible?", "is": True}]
    build(tmp_path, doc)
    fake = Fake()
    listen = Mock(side_effect=[grade(False), grade(True)])
    monkeypatch.setattr(speech, "inspect", listen)
    monkeypatch.setattr(speech, "clean", Mock(return_value=None))
    monkeypatch.setattr(
        semantic, "inspect", Mock(side_effect=[grade(False), grade(True)] * 2)
    )
    monkeypatch.setattr(
        continuity, "assess", lambda *args: (dict(blocked=False, incidents=[]), None)
    )
    state = generation.execute("scene.json", provider=fake, continuity_policy="strict")
    assert state["status"] == "completed"
    report = state["sound_first"]
    assert report["seed"] == 104730 and not report["fallback"]
    assert len(report["attempts"]) == 2 and report["seconds"] > 0
    a, b, c, d = fake.calls
    assert a["resolution"] == "256x160" and a["prompt"] == b["prompt"]
    assert c["resolution"] == "320x192" and c["audio_prompt_type"] == "AS"
    assert "audio_guide2" not in c and "<Audio" not in c["prompt"]
    assert dict(c, seed=d["seed"]) == d and c["seed"] != d["seed"]
    assert state["speech"]["soundtrack"]["passed"]
    assert state["speech"]["observations"] == [1]
    generation.execute(run_id=state["run_id"], provider=fake)
    assert len(fake.calls) == 4 and listen.call_count == 2


def test_fallback(doc, tmp_path, monkeypatch):
    doc["generation"]["draft_limit"] = 2
    build(tmp_path, doc)
    fake = Fake()
    monkeypatch.setattr(
        speech, "inspect", Mock(side_effect=[grade(False), grade(False), grade(True)])
    )
    monkeypatch.setattr(speech, "clean", Mock(return_value=None))
    state = generation.execute("scene.json", provider=fake)
    assert state["sound_first"]["fallback"] and state["sound_first"]["note"]
    assert [s["audio_prompt_type"] for s in fake.calls] == ["AB"] * 3
    assert state["speech"]["passed"]


def test_resume_after_take_failure(doc, tmp_path, monkeypatch):
    build(tmp_path, doc)
    listen = Mock(return_value=grade(True))
    monkeypatch.setattr(speech, "inspect", listen)
    fake = Fake()
    provider = Mock()

    def submit(request, folder):
        if request["settings"]["audio_prompt_type"] == "AS":
            raise RuntimeError("job failed")
        return fake.generate(request, folder)

    provider.generate.side_effect = submit
    with pytest.raises(RuntimeError, match="Run .* failed"):
        generation.execute("scene.json", provider=provider)
    run = next((tmp_path / "r").glob("*/plan.json")).parent.name
    result = generation.execute(run_id=run, provider=fake)
    assert result["status"] == "completed"
    assert [s["audio_prompt_type"] for s in fake.calls] == ["AB", "AS"]
    listen.assert_called_once()


def test_uncertain(doc, tmp_path):
    build(tmp_path, doc)
    fake = Mock()
    fake.generate.side_effect = UncertainJob("uncertain")
    with pytest.raises(RuntimeError) as exc:
        generation.execute("scene.json", provider=fake)
    assert isinstance(exc.value.__cause__, UncertainJob)
    fake.generate.assert_called_once()


def test_clean_continuation(doc, tmp_path, monkeypatch):
    doc["generation"]["draft_limit"] = 1
    first = doc["scenes"][0]
    doc["scenes"].append(dict(first, id="two", previous_frame=True))
    first.pop("dialogue")
    first["actions"][0]["steps"] = True
    doc["duration_seconds"] = 12
    build(tmp_path, doc)
    fake = Fake()
    listen = Mock(
        side_effect=[dict(grade(False), changes=[dict(kind="insert")]), grade(True)]
    )
    monkeypatch.setattr(speech, "inspect", listen)
    cleaned = ff(
        tmp_path / "clean.wav",
        "-f",
        "lavfi",
        "-i",
        "sine=duration=6:sample_rate=48000",
        "-ac",
        2,
    )
    monkeypatch.setattr(speech, "clean", Mock(return_value=(cleaned, [[1, 2]])))
    state = generation.execute("scene.json", provider=fake)
    silent, spoken = state["scenes"]
    assert "sound_first" not in silent and "steps" in silent
    assert len(fake.calls) == 3 and listen.call_count == 2
    _, draft, take = fake.calls
    assert draft["image_start"] == take["image_start"]
    assert spoken["speech"]["removed"] == [[1, 2]]
    assert spoken["speech"]["soundtrack"]["passed"]
    guide = sound.hybrid.pcm(take["audio_guide"])
    assert np.allclose(guide[2000:290000], sound.hybrid.pcm(cleaned), atol=0.00004)


def test_plain_prompt_and_long_scene(doc, tmp_path):
    scene = doc["scenes"][0]
    scene.pop("prompt_format")
    request = build(tmp_path, doc)["units"][0]["request"]
    prompt = request["sound_first"]["prompt"]
    assert "<Audio" not in prompt and "<d>" not in prompt and "Line 0" not in prompt
    assert "is speaking" in prompt and "off screen" in prompt
    doc["duration_seconds"] = scene["duration_seconds"] = 21
    scene["actions"][1]["duration_seconds"] = 18
    with pytest.raises(ValueError, match="sound_first"):
        build(tmp_path, doc)


def test_repeated_fault_stops_drafts(tmp_path, monkeypatch):
    monkeypatch.setattr(sound, "record", Mock())
    monkeypatch.setattr(sound, "listen", Mock(side_effect=ValueError("wrong size")))
    settings = dict(resolution="1024x576", seed=1)
    request = dict(settings=settings, sound_first=dict(limit=6, seed=1))
    result = sound.choose(None, request, {}, None, tmp_path)
    assert result["fallback"] and len(result["attempts"]) == 2


def test_sound_tail_is_cut(tmp_path):
    request = dict(settings=dict(video_length=24))
    for name, seconds in (("tail", 1.115), ("long", 1.5), ("short", 0.9)):
        source = f"sine=duration={seconds}:sample_rate=48000"
        raw = ff(tmp_path / f"{name}.wav", "-f", "lavfi", "-i", source, "-ac", 2)
        if name == "tail":
            assert (
                len(sound.hybrid.pcm(sound.extract(tmp_path, raw, None, request)))
                == 48000
            )
        else:
            with pytest.raises(ValueError, match="duration"):
                sound.extract(tmp_path, raw, None, request)


def test_draft_size():
    assert sound.resolution("1024x576") == "256x128"
    assert sound.resolution("576x1024") == "128x256"
    assert sound.resolution("1024x1024") == "256x256"
    assert sound.resolution("160x96") == "160x96"


def test_waveform():
    a = np.random.default_rng(1).normal(size=(48000, 2))
    assert sound.compare(a, a)["passed"]
    assert not sound.compare(a, a * 0.1)["passed"]
    assert not sound.compare(a, -a)["passed"]
    assert not sound.compare(a, a[:-4800])["passed"]
    assert sound.compare(a[:-5520], a)["passed"]
    assert not sound.compare(a[:-12000], a)["passed"]
    delayed = sound.compare(a, np.roll(a, 2400, axis=0))
    assert not delayed["passed"] and delayed["lag"] == pytest.approx(0.05)


@pytest.mark.parametrize(
    "drafts,winner,tries",
    [
        (["glued", "good", "raw"], 1, 2),
        (["glued", "cut", "glued"], 1, 3),
        (["glued", "glued", "raw"], 1, 3),
        (["cut", "raw", "good", "good"], 2, 3),
        (["cut", "cut", "raw"], 1, 3),
        (["raw", "raw", "wrong"], 1, 3),
        (["wrong", "wrong"], None, 2),
    ],
)
def test_choice_and_old_receipts(tmp_path, monkeypatch, drafts, winner, tries):
    provider = Mock()
    request = dict(
        settings=dict(resolution="512x320"), sound_first=dict(seed=7, limit=len(drafts))
    )
    cache = Mock()
    cache.stage.return_value = tmp_path / "guide.wav"
    cache.stage.return_value.touch()
    monkeypatch.setattr(sound.assembly, "validate_master", Mock())
    monkeypatch.setattr(sound, "environment", dict)
    unit = dict(
        id="take",
        duration_seconds=7,
        speech_check="script",
        dialogue=[dict(text="Welcome back", language="en")],
    )
    reports = []
    cuts = []
    write(tmp_path / "selection.json", dict(version=2, fallback=True))
    for i, kind in enumerate(drafts):
        folder = tmp_path / str(i)
        folder.mkdir()
        raw = folder / "raw"
        raw.touch()
        write(folder / "draft.json", dict(path=str(raw), sha256=digest(raw)))
        write(folder / "check.json", dict(version=2, seconds=0, choice=None))
        if kind == "good":
            reports.append(grade(True))
        elif kind == "glued":
            reports.append(dict(grade(True), glued=[[0, 4 - i, "woodland"]]))
        elif kind == "wrong":
            reports.append(dict(grade(False), changes=[dict(kind="delete")]))
        else:
            end = 4 - i
            row = dict(
                heard="Welcome back",
                no_speech=0.1,
                logprob=-0.1,
                spans=[[0, end], [5, 6]],
                alone=["garble", "Welcome back"],
            )
            reports.append(grade(False) | speech.grade(unit, [row]))
            cuts.append((folder / "cut", [[0, end]]) if kind == "cut" else None)
            if kind == "cut":
                reports.append(grade(True))
    listen = Mock(side_effect=reports)
    monkeypatch.setattr(speech, "inspect", listen)
    monkeypatch.setattr(speech, "clean", Mock(side_effect=cuts))
    args = provider, request, unit, cache, tmp_path
    result = sound.choose(*args)
    assert len(result["attempts"]) == tries
    assert result["note"] and result["fallback"] == (winner is None)
    if winner is not None:
        assert result["seed"] == result["attempts"][winner]["seed"]
        assert result["extra"] == (
            0 if drafts[winner] in ("good", "glued") else 4 - winner
        )
        assert bool(result["removed_seconds"]) == (drafts[winner] == "cut")
    count = listen.call_count
    assert sound.choose(*args) == result
    assert listen.call_count == count
    provider.generate.assert_not_called()


def test_bad_kept_sound_does_not_ask_for_new_pictures(doc, tmp_path, monkeypatch):
    doc["scenes"][0]["checks"] = [{"ask": "Visible?", "is": True}]
    doc["generation"]["draft_limit"] = 1
    build(tmp_path, doc)
    fake = Fake()
    heard = dict(
        grade(False),
        changes=[dict(kind="insert", expected=[], heard=["more"])],
        extra=[[0.2, 1.0, "more"]],
        transcript_exact=True,
    )
    monkeypatch.setattr(speech, "inspect", Mock(return_value=heard))
    monkeypatch.setattr(speech, "clean", Mock(return_value=None))
    monkeypatch.setattr(semantic, "inspect", Mock(return_value=grade(True)))
    monkeypatch.setattr(
        continuity, "assess", lambda *args: (dict(blocked=False, incidents=[]), None)
    )
    generation.execute(
        "scene.json", provider=fake, continuity_policy="strict", retries=2
    )
    assert [s["audio_prompt_type"] for s in fake.calls] == ["AB", "AS"]
