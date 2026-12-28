from pathlib import Path

import numpy as np
import pytest

from video_factory.qa import hybrid as h
from video_factory.qa import speech_chain
from video_factory.qa.speech_chain import align, dialogue_words, hesitation_only
from video_factory.qa.speech_worker import align_scenes, listening_windows
from video_factory.storage import digest, read, write


def scene():
    return dict(
        id="cut",
        duration_seconds=4,
        actions=[
            dict(id="intro", duration_seconds=1),
            dict(id="talk", duration_seconds=2),
            dict(id="tail", duration_seconds=1),
        ],
        dialogue=[
            dict(
                speaker="host",
                action_id="talk",
                text="Good morning!",
                language="English",
            )
        ],
    )


def windows():
    return h.timeline(dict(scenes=[scene()]), dict(units=[scene()]))


def obs(text, lang="en", confidence=0.97):
    return dict(
        heard=text,
        spans=[[1.1, 2.2]],
        no_speech=0.02,
        logprob=-0.2,
        expected_language="en",
        detected_language=lang,
        confidence=confidence,
    )


def test_slots_and_cuts():
    s = scene()
    slots = h.timeline(dict(scenes=[s, s]), dict(units=[s, s]))
    assert [(r["start"], r["end"]) for r in slots] == [
        (0, 1),
        (1, 3),
        (3, 4),
        (4, 5),
        (5, 7),
        (7, 8),
    ]
    assert slots[4]["speaker"] == "host"


@pytest.mark.parametrize(
    "change",
    [
        dict(id="wrong"),
        dict(duration_seconds=5),
        dict(actions=[]),
        dict(dialogue=[{"text": "lost"}]),
    ],
)
def test_bad_script(change):
    with pytest.raises(ValueError):
        h.timeline(dict(scenes=[dict(scene(), **change)]), dict(units=[scene()]))


def test_mismatch_and_language():
    line = windows()[1]
    assert h.classify(line, obs("good morning"))["issues"] == []
    assert h.classify(line, obs("Bom dia", "pt"))["issues"] == [
        "text_mismatch",
        "wrong_language",
    ]
    assert h.classify(line, obs("Bom dia", "pt", 0.3))["issues"] == ["text_mismatch"]
    assert h.classify(line, dict(heard="", spans=[], expected_language="en"))[
        "issues"
    ] == ["missing_speech", "uncertain_speech"]


def test_language_alone_and_weak_recognition_never_replace(tmp_path):
    line = windows()[1]
    rows = [
        h.classify(line, obs("Good morning", "pt")),
        h.classify(line, obs("Other words", "nl", 0.32)),
        h.classify(line, dict(obs("Other words"), spans=[])),
        h.classify(line, dict(obs("Other words"), spans=[[1, 1.2]])),
    ]
    assert all(r["issues"] for r in rows)
    assert not h.propose(tmp_path, {"voices": {"host": {"provider": "unused"}}}, rows)


def test_name_variants_match_only_the_expected_position(tmp_path):
    variants = h.name_variants({"name_variants": {"Marin": ["Maren"]}})
    slot = dict(windows()[1], text="I am Marin.")
    row = h.classify(slot, obs("I am Maren"), variants)
    assert row["issues"] == [] and row["heard"] == "I am Maren"
    assert h.classify(slot, obs("I am Maren again"), variants)["issues"] == [
        "text_mismatch"
    ]
    assert not h.propose(tmp_path, {}, [row])
    with pytest.raises(ValueError):
        h.name_variants({"name_variants": {"Marin": ["another word"]}})


def test_source_without_script_is_not_silence(tmp_path):
    cut = dict(id="source", duration_seconds=4, finish=dict(source="take.mov"))
    (slot,) = h.timeline(dict(scenes=[cut]), dict(units=[cut]))
    row = h.classify(slot, obs("Real dialogue"))
    assert row["issues"] == ["unknown_script"] and row["heard"] == "Real dialogue"
    reaction = h.classify(slot, obs("Hmm"))
    assert h.protect_performance([reaction])[0]["deferred"] == "unknown_script"
    assert not h.propose(tmp_path, {}, [row])


def test_silent_scene_and_clean_take(tmp_path):
    silent = dict(scene(), dialogue=[])
    (slot,) = h.timeline(dict(scenes=[silent]), dict(units=[silent]))
    clean = h.classify(windows()[1], obs("Good morning"))
    quiet = h.classify(slot, dict(spans=[], heard=""))
    repeated = h.classify(slot, obs("word word word"))
    assert not h.propose(tmp_path, {}, h.protect_performance([clean, quiet, repeated]))
    a, _, b = windows()
    before = h.classify(a, obs("unexpected words"))
    after = h.classify(b, obs("unplanned voice"))
    assert h.propose(tmp_path, {}, h.protect_performance([before, clean, after])) == [
        (before, None),
        (after, None),
    ]


def test_missing_worker_packages(tmp_path):
    with pytest.raises(ValueError, match="silero-vad"):
        h.worker(
            tmp_path,
            "before",
            dict(model="test", packages=str(tmp_path / "missing")),
            "input",
            "output",
        )


def test_spill_and_reactions_are_protected(tmp_path):
    a, b, c = windows()
    rows = [
        h.classify(a, obs("Ha ha ha")),
        h.classify(b, obs("Good")),
        h.classify(c, obs("morning")),
    ]
    h.protect_performance(rows)
    assert h.propose(tmp_path, {}, rows) == []
    assert rows[1]["deferred"] == rows[2]["deferred"] == "possible_timing_shift"


def test_unsafe_edits(tmp_path, monkeypatch):
    a, b, _ = windows()
    noise = h.classify(a, dict(obs("radio sound"), logprob=-2))
    bad = h.classify(b, obs("Not that"))
    assert not h.propose(tmp_path, {}, [noise, bad])
    assert bad["deferred"] == "no_voice_profile"
    monkeypatch.setattr(h.postprocessing, "generate", lambda *args: Path("long.wav"))
    monkeypatch.setattr(h.media, "length", lambda p: 2.1)
    cfg = dict(
        voices=dict(
            host=dict(
                provider="qwen3_tts_voicedesign",
                voice="warm",
                language="english",
                seed=12,
            )
        )
    )
    row = h.classify(b, obs("Not that"))
    assert not h.propose(tmp_path, cfg, [row])
    assert row["deferred"] == "take_too_long"


def test_remix_preserves_other_audio(tmp_path, monkeypatch):
    audio = np.full((4 * 48000, 2), 0.2, np.float32)
    bed = np.full_like(audio, 0.01)
    monkeypatch.setattr(h, "pcm", lambda p: (audio if p == "original" else bed).copy())
    monkeypatch.setattr(h.media, "ff", lambda p, *args: p)
    row = dict(start=1, end=3, spans=[[1.6, 2.1]])
    h.remix(tmp_path, "original", "bed", [(row, None)], 4, {})
    mixed = np.fromfile(tmp_path / "mix.f32", np.float32).reshape(-1, 2)
    assert np.array_equal(mixed[:60000], audio[:60000])
    assert np.array_equal(mixed[-60000:], audio[-60000:])
    assert np.allclose(mixed[80000:95000], bed[80000:95000])


def test_second_decode_minor_and_absent_voice(tmp_path):
    line = windows()[1]
    script = h.classify(
        line, dict(obs("Bom dia", "pt"), script_language_heard="Good morning")
    )
    minor = h.classify(dict(line, text="I am Marin"), obs("I am Maren"))
    missing = h.classify(line, dict(obs(""), spans=[]))
    assert script["deferred"] == "script_language_match"
    assert minor["deferred"] == "minor_difference"
    assert missing["deferred"] == "no_vad_speech"
    assert not h.propose(
        tmp_path, {"voices": {"host": {"provider": "unused"}}}, [script, minor, missing]
    )


def test_boundary_alignment_and_worker_limit(tmp_path):
    slots = windows()
    before, line, after = listening_windows(slots, [dict(start=8000, end=54000)])
    assert before["right"] == line["left"] == 8000
    assert after["left"] == line["right"] == 54000
    left, right, _ = listening_windows(slots, [dict(start=100, end=30000)])
    assert left["boundary_review"] and right["boundary_review"]
    protected = h.classify(slots[0], dict(obs("unplanned words"), boundary_review=True))
    assert not h.propose(tmp_path, {}, [protected])
    slots[0]["text"] = "First line"
    assert listening_windows(slots, [dict(start=8000, end=22000)])[1]["boundary_review"]
    with pytest.raises(ValueError, match="30 seconds"):
        listening_windows([dict(start=0, end=30.1)], [])


def test_changed_neighbor_with_same_issue_blocks_preview():
    line = windows()[1]
    before = h.classify(line, obs("Good night"))
    after = h.classify(line, obs("Different words"))
    assert h.assess_preview([before], [after], []) == ([1], [])


def test_voice_matches_reference_and_limits_peak():
    line = np.full((2400, 2), 0.25)
    assert h.speech_gain(line / 2, line) == pytest.approx(0.5)
    assert h.speech_gain(line * 4, line) * line.max() <= 0.901
    with pytest.raises(ValueError):
        h.speech_gain(line, line * 0)


@pytest.mark.parametrize("failure", [None, "neighbor", "unresolved"])
def test_roundtrip(tmp_path, monkeypatch, failure):
    run = "a" * 32
    folder = tmp_path / run
    cfg = tmp_path / "settings.json"
    (tmp_path / "test").touch()
    write(cfg, dict(model="test", weights="test", yaml="test", python="test"))
    script = folder / "script.json"
    write(script, dict(scenes=[scene()]))
    write(folder / "plan.json", dict(scenario_sha256=digest(script), units=[scene()]))
    source = tmp_path / "original.mp4"
    source.write_bytes(b"original")
    write(folder / "status.json", dict(status="completed", final=str(source)))
    monkeypatch.setattr(h.storage, "environment", lambda: dict(runs=tmp_path))
    monkeypatch.setattr(h.media, "info", lambda p: (4,))
    calls = []

    def infer(path, name, config, src, dest, **kwargs):
        calls.append(name)
        if name == "separate":
            return
        quiet = dict(spans=[], heard="", expected_language="")
        write(
            dest,
            [
                obs("extra words")
                if name == "before" or failure == "unresolved"
                else quiet,
                obs(
                    "broken line"
                    if name == "after" and failure == "neighbor"
                    else "Good morning"
                ),
                quiet,
            ],
        )

    monkeypatch.setattr(h, "worker", infer)
    monkeypatch.setattr(h, "remix", lambda p, *args: p / "preview.mp4")
    first = h.hybrid(run, cfg, True)
    assert first["candidate"] == str(source) and calls == ["before"]
    second = h.hybrid(run, cfg)
    assert calls == ["before", "before", "separate", "after"]
    assert second["before"] == 1 and second["after"] == int(bool(failure))
    assert second["regressions"] == ([1] if failure == "neighbor" else [])
    assert second["unresolved_edits"] == ([0] if failure == "unresolved" else [])
    assert second["candidate"] == (str(source) if failure else second["preview"])
    assert second["needs_review"] and second["folder"] != first["folder"]
    assert read(Path(second["folder"]) / "result.json") == second
    assert source.read_bytes() == b"original"


def test_speaker_language_follows_script(tmp_path, monkeypatch):
    settings = []

    def generate(dest, request):
        settings.append(request)
        return dest / "take.wav"

    monkeypatch.setattr(h.postprocessing, "generate", generate)
    monkeypatch.setattr(h.media, "length", lambda _: 1)
    cfg = dict(
        voices=dict(
            host=dict(
                provider="qwen3_tts_voicedesign",
                language="russian",
                voice="warm",
                seed=1,
            )
        )
    )
    row = h.classify(windows()[1], obs("Bom dia", "pt"))
    assert len(h.propose(tmp_path, cfg, [row])) == 1
    assert settings[0]["model_mode"] == "english"
    assert cfg["voices"]["host"]["language"] == "russian"
    row["expected_language"] = "vi"
    assert not h.propose(tmp_path, cfg, [row])


@pytest.fixture(params=[0, 47.25, 600])
def timed_review(request):
    """Synthetic layout. Decisions must not depend on the timeline offset."""
    base = request.param

    def line(a, b, text, heard, spans, **extra):
        return h.classify(
            dict(
                scene="cut",
                start=base + a,
                end=base + b,
                text=text,
                speaker="host",
                emotion=None,
            ),
            dict(obs(heard), spans=[[base + x, base + y] for x, y in spans], **extra),
        )

    def prefix(a, b, spans, text):
        return line(
            a,
            b,
            text,
            "A stray sentence. " + text,
            spans,
            boundary_review=True,
            tail_check=dict(
                start=base + spans[0][1], heard=text, logprob=-0.2, no_speech=0.02
            ),
        )

    rows = [
        line(0, 5, "", "Rain tomorrow. Wait here.", [[1, 3], [4, 4.9]]),
        line(
            5,
            10,
            "Wait here until late.",
            "Until late.",
            [[5, 8]],
            boundary_review=True,
        ),
        line(
            20,
            24,
            "I... um... I've finished.",
            "I've finished.",
            [[21, 22], [22.5, 23.5]],
        ),
        prefix(
            30, 40, [[30, 31.5], [32, 34], [34.5, 37]], "We should visit the library."
        ),
        line(
            50,
            58,
            "All right, you wanna start?",
            "Alright, ya want to start?",
            [[51, 52], [53, 56]],
        ),
        prefix(60, 70, [[61, 63], [63.5, 64.5], [65, 67]], "Bring the blue book."),
        line(
            70,
            76,
            "Meet at home before dinner.",
            "Meet at home.",
            [[70.5, 71.5], [75.5, 76]],
        ),
        line(76, 78, "", "Home before dinner.", [[76, 77.5]]),
    ]
    return base, rows


def test_preserve_performance_and_only_clean_confirmed_prefix(tmp_path, timed_review):
    base, rows = timed_review
    h.protect_performance(rows)
    edits = h.propose(tmp_path, {"voices": {"host": {"provider": "unused"}}}, rows)
    assert [(r["remove_prefix"], take) for r, take in edits] == [
        ([base + 30, base + 31.5], None),
        ([base + 61, base + 63], None),
    ]
    assert rows[0]["deferred"] == "possible_timing_shift"
    assert rows[2]["deferred"] == "hesitation"
    assert not rows[4]["issues"]
    assert rows[-1]["deferred"] == rows[-2]["deferred"] == "possible_timing_shift"
    for row, _ in edits:
        assert h.edit_bounds(row)[1] < row["spans"][1][0]


@pytest.mark.parametrize(
    "check",
    [None, dict(start=1.8, heard="the last words", no_speech=0.02, logprob=-0.1)],
)
def test_no_prefix_edit_without_complete_verified_tail(tmp_path, check):
    slot = dict(windows()[1], text="Save the last words")
    evidence = dict(
        obs("Stray speech. Save the last words"),
        spans=[[1, 1.8], [2, 2.9]],
        tail_check=check,
    )
    row = h.classify(slot, evidence)
    assert row["deferred"] == "unverified_prefix"
    assert not h.propose(tmp_path, {"voices": {"host": {"provider": "unused"}}}, [row])


def test_render_preflight_rejects_missing_paths_before_execute(tmp_path, monkeypatch):
    from video_factory import cli

    monkeypatch.setattr(
        "video_factory.cli.execute", lambda *a, **kw: pytest.fail("render started")
    )
    scenario = tmp_path / "scenario.json"
    write(scenario, dict(scenes=[scene()]))
    config = tmp_path / "settings.json"
    args = ["render", str(scenario), "--hybrid", str(config)]
    assert cli.main(args) == 1
    valid = dict(
        model=scenario.name,
        weights=scenario.name,
        yaml=scenario.name,
        python=scenario.name,
    )
    for key in ("model", "weights", "yaml", "python", "packages", "script"):
        write(config, {**valid, key: "missing"})
        assert cli.main(args) == 1
    write(config, valid)
    h.preflight(config, scenario)


def test_wrong_mouth_rejected(tmp_path):
    line = dict(windows()[1], take_start=1)
    with pytest.raises(ValueError, match="speaker"):
        h.sync_mouths(
            tmp_path,
            "source",
            [(line, "take")],
            {"cut": {"talk": {"speaker": "someone_else"}}},
        )


EXTRA = (0.2, 1.4, "purple engine sandwich")
HELLO = (1.8, 2.6, "My name is Marin")
REPLY = (2.9, 3.9, "Marin? Please come this way")
SCRIPT = [
    dict(text="My name is Marin."),
    dict(text="Marin? Please come this way."),
]


def listener(regions, **quality):
    """Transcribe exactly the regions that fit in the requested interval."""

    def recognize(start, end, language):
        heard = [t for a, b, t in regions if a >= start - 1e-6 and b <= end + 1e-6]
        return dict(
            dict(heard=" ".join(heard), no_speech=0.01, logprob=-0.2), **quality
        )

    return recognize


def chain(regions, lines=SCRIPT, variants=None, **quality):
    spans = [region[:2] for region in regions]
    return align(lines, spans, "en", variants or {}, listener(regions, **quality))


def test_chain_removes_only_a_leading_extra():
    result = chain([EXTRA, HELLO, REPLY])
    assert result["remove"] == EXTRA[:2]
    assert [(r["start"], r["end"]) for r in result["lines"]] == [HELLO[:2], REPLY[:2]]
    assert "purple" not in result["transcript"]


def test_chain_keeps_late_but_complete_performance():
    result = chain([HELLO, REPLY])
    assert result["remove"] is None
    assert [r["heard"] for r in result["lines"]] == [HELLO[2], REPLY[2]]


def test_chain_name_variants_are_explicit():
    misheard = [EXTRA, (1.8, 2.6, "My name is Maren"), REPLY]
    assert chain(misheard) is None
    assert chain(misheard, variants={"marin": ["maren"]})["remove"] == EXTRA[:2]


@pytest.mark.parametrize(
    "regions",
    [
        [HELLO, (2.65, 2.85, "purple engine"), REPLY],
        [HELLO, REPLY, (4.2, 5, "purple engine")],
        [(1.0, 1.4, "purple engine"), HELLO, REPLY],
        [(0.2, 1.7, "purple engine"), HELLO, REPLY],
        [(0.2, 1.4, "purple purple"), HELLO, REPLY],
        [(0.2, 1.4, "My name is Marin"), HELLO, REPLY],
        [EXTRA, HELLO, (2.9, 3.9, "Marin? Please come")],
        [EXTRA, REPLY, (4.2, 5, "My name is Marin")],
        [HELLO, (2.65, 2.85, ""), REPLY],
    ],
    ids=[
        "middle",
        "trailing",
        "too-short",
        "no-pause",
        "repeated-word",
        "repeated-line",
        "lost-words",
        "wrong-order",
        "ambiguous-split",
    ],
)
def test_chain_leaves_uncertain_scenes_for_review(regions):
    assert chain(regions) is None


@pytest.mark.parametrize("quality", [dict(no_speech=0.6), dict(logprob=-1.5)])
def test_chain_requires_confident_recognition(quality):
    assert chain([EXTRA, HELLO, REPLY], **quality) is None


def test_chain_requires_the_whole_remainder_to_match():
    regions = [EXTRA, HELLO, REPLY]
    listen = listener(regions)

    def recognize(start, end, language):
        result = listen(start, end, language)
        if (start, end) == (HELLO[0], REPLY[1]):
            result["heard"] += " and another thing"
        return result

    spans = [region[:2] for region in regions]
    assert align(SCRIPT, spans, "en", {}, recognize) is None


def two_scenes():
    slots = [
        dict(scene="one", start=0, end=1.5, text=SCRIPT[0]["text"]),
        dict(scene="one", start=1.5, end=4, text=SCRIPT[1]["text"]),
        dict(scene="two", start=4, end=6, text="Good morning everyone."),
    ]
    rows = [
        dict(
            expected_language="en",
            detected_language="en",
            boundary_review=True,
            spans=[[s["start"], s["end"]]],
        )
        for s in slots
    ]
    return slots, rows


def samples_of(regions):
    return [dict(start=round(a * 16000), end=round(b * 16000)) for a, b, _ in regions]


def test_scene_alignment_stays_inside_its_cut():
    slots, rows = two_scenes()
    heard = [EXTRA, HELLO, REPLY, (4.5, 5.5, "Good morning everyone")]
    align_scenes(slots, rows, samples_of(heard), {}, listener(heard))
    first, second, other = [row.get("alignment") for row in rows]
    assert first["remove"] == EXTRA[:2]
    assert second["remove"] is None
    assert second["line"]["start"] == REPLY[0]
    assert other is None


def test_scene_alignment_rejects_voice_crossing_the_cut():
    slots, rows = two_scenes()
    heard = [EXTRA, HELLO, (2.9, 4.3, REPLY[2])]
    align_scenes(slots, rows, samples_of(heard), {}, listener(heard))
    assert not any("alignment" in row for row in rows)


def test_aligned_scene_edits_only_the_extra_voice(tmp_path, monkeypatch):
    slots = [
        dict(scene="one", start=0, end=1, speaker="a", **SCRIPT[0]),
        dict(scene="one", start=1, end=4, speaker="b", **SCRIPT[1]),
    ]
    alignment = dict(scene_start=0, transcript="", line={}, remove=None)
    found = [
        dict(obs("purple engine"), alignment=dict(alignment, remove=[0.2, 1.4])),
        dict(obs("sandwich My name is Marin"), alignment=alignment),
    ]
    monkeypatch.setattr(h, "worker", lambda f, n, c, s, dest, **kw: write(dest, found))
    rows = h.inspect_audio(tmp_path, "before", {}, "source", slots)
    assert [row["issues"] for row in rows] == [["unexpected_speech"], []]
    assert rows[1]["slot_issues"]
    edits = h.propose(tmp_path, {}, rows)
    assert edits == [(rows[0], None)]
    # The extra voice continues past its own slot, up to 1.4 s.
    assert h.edit_bounds(rows[0]) == pytest.approx((0.12, 1.48))

    audio = np.full((4 * 48000, 2), 0.2, np.float32)
    bed = np.full_like(audio, 0.01)
    monkeypatch.setattr(h, "pcm", lambda p: (audio if p == "source" else bed).copy())
    monkeypatch.setattr(h.media, "ff", lambda p, *args: p)
    h.remix(tmp_path, "source", "bed", edits, 4, {})
    mixed = np.fromfile(tmp_path / "mix.f32", np.float32).reshape(-1, 2)
    assert np.allclose(mixed[round(0.2 * 48000) : round(1.4 * 48000)], 0.01)
    assert np.array_equal(mixed[round(1.49 * 48000) :], audio[round(1.49 * 48000) :])


def test_lost_alignment_blocks_preview():
    row = dict(scene="one", start=0, end=1, heard="", issues=["unexpected_speech"])
    old = dict(row, alignment={})
    clean = dict(row, issues=[])
    assert h.assess_preview([old], [dict(clean, alignment={})], [(old, None)]) == (
        [],
        [],
    )
    assert h.assess_preview([old], [clean], [(old, None)]) == ([], [0])


def test_mouth_review_marks_the_edited_interval():
    row = dict(spans=[[1, 2], [3, 4]])
    removed = h.mouth_review(dict(row, remove_prefix=[1, 2]), None)
    assert removed["reason"] == "possible_silent_mouth_motion"
    assert removed["intervals"] == [[1, 2]]
    replaced = h.mouth_review(row, "take.wav")
    assert replaced["reason"] == "check_lip_sync"
    assert replaced["intervals"] == row["spans"]


def test_export_aac(tmp_path):
    from video_factory import cli

    video = ["-f", "lavfi", "-i", "testsrc2=size=160x96:rate=24:duration=1"]
    tone = ["-f", "lavfi", "-i", "sine=duration=1", "-c:a", "alac"]
    source = h.media.ff(tmp_path / "preview.mp4", *video, *tone, "-c:v", "libx264")
    before = digest(source)
    output = tmp_path / "publish" / "final.mp4"
    assert cli.main(["export-aac", str(source), str(output)]) == 0
    assert h.media.info(source)[4]["codec_name"] == "alac"
    assert h.media.info(output)[4]["codec_name"] == "aac"
    exported = digest(output)
    with pytest.raises(FileExistsError):
        h.export_aac(source, output)
    with pytest.raises(FileExistsError):
        h.export_aac(source, source)
    with pytest.raises(ValueError, match="new .mp4"):
        h.export_aac(source, tmp_path / "final.wav")
    silent = h.media.ff(tmp_path / "silent.mp4", *video, "-c:v", "libx264")
    with pytest.raises(ValueError, match="with audio"):
        h.export_aac(silent, tmp_path / "other.mp4")
    assert (digest(source), digest(output)) == (before, exported)


def directed(**kw):
    from video_factory.providers.h3 import PROFILE, compile_clips

    line = dict(
        speaker="guide", text="Good evening.", language="English", action_id="talk"
    )
    doc = dict(
        duration_seconds=25,
        starting_frame={"strategy": "provided", "asset": "start"},
        references=[],
        dialogue=[line],
        actions=[
            dict(id="walk", duration_seconds=15, action="Walk"),
            dict(id="talk", duration_seconds=8, action="Turn", actors=["guide"]),
            dict(id="rest", duration_seconds=2, action="Pause"),
        ],
    )
    doc.update(kw)
    generation = dict(PROFILE["generation"], width=160, height=96, seed=1)
    return compile_clips(doc, {"start": "frame.png"}, generation)


def test_speech_direction_is_opt_in_and_uses_clip_time():
    plain = directed()
    assert directed(speech_direction=False) == plain
    assert not any("Audio:" in clip["settings"]["prompt"] for clip in plain)
    quiet, spoken = [c["settings"]["prompt"] for c in directed(speech_direction=True)]
    assert "Audio: no speech or narration throughout" in quiet
    assert "Audio: 0-8s guide only in English" in spoken
    assert "Outside these windows, no voices" in spoken
    assert spoken.count("Good evening.") == 1


def test_speech_direction_requires_bound_lines():
    loose = dict(speaker="guide", text="Good evening.", language="English")
    directed(dialogue=[loose])
    with pytest.raises(ValueError, match="action_id"):
        directed(dialogue=[loose], speech_direction=True)


@pytest.mark.parametrize(
    "language, expected, heard, same",
    [
        ("en", "We... um... we're ready.", "We're ready.", True),
        ("en", "We should, uh, go now.", "We should go now.", True),
        ("ru", "Я... эм... я готов.", "Я готов.", True),
        ("de", "Wir... wir gehen jetzt.", "Wir gehen jetzt.", True),
        ("", "Open the... open the door.", "Open the door.", True),
        ("de", "Er geht um acht.", "Geht acht.", False),
        ("en", "We should go now.", "We should now.", False),
        ("en", "Wait... open the door.", "Open the door.", False),
        ("ru", "Я готов.", "Ты готов.", False),
    ],
)
def test_hesitation_in_any_language(language, expected, heard, same):
    assert hesitation_only(expected, heard, language) is same
    assert hesitation_only(heard, expected, language) is same


def test_language_rules_are_data(monkeypatch):
    assert dialogue_words("You wanna go", "en") == ["you", "want", "to", "go"]
    assert dialogue_words("You wanna go", "de") == ["you", "wanna", "go"]
    rules = dict(equivalents={"foo": "bar baz"}, fillers=["zz"], reactions=["brr"])
    monkeypatch.setitem(speech_chain.RULES["languages"], "xx", rules)
    assert dialogue_words("Foo", "xx") == ["bar", "baz"]
    assert hesitation_only("Open zz foo", "Open bar baz", "xx")
    row = h.classify(windows()[0], dict(obs("Brr brr"), expected_language="xx"))
    assert h.protect_performance([row])[0]["deferred"] == "reaction"


def test_letter_variants_match_in_lines_and_names():
    line = dict(windows()[1], text="Алёна всё нашла", language="Russian")
    for text in ("Алена все нашла", "Але\u0308на все\u0308 нашла"):
        heard = dict(obs(text, "ru"), expected_language="ru")
        assert h.classify(line, heard)["issues"] == []
    variants = h.name_variants({"name_variants": {"Алёна": ["Алина"]}})
    heard = dict(obs("Алина всё нашла", "ru"), expected_language="ru")
    assert h.classify(line, heard, variants)["issues"] == []
