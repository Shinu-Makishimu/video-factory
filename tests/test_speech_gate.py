import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import numpy as np
import pytest

from video_factory import generation
from video_factory.postprocessing import Cache
from video_factory.qa import continuity, hybrid, semantic, speech, speech_worker
from video_factory.qa.speech_chain import ranked, reactions, removals
from video_factory.storage import environment, read, write


def unit(*lines):
    return dict(
        id="shot",
        speech_check="script",
        duration_seconds=2,
        dialogue=[dict(text=t, language="test") for t in lines],
    )


def observation(text, **kw):
    return dict(dict(spans=[[0, 1]], no_speech=0.1, logprob=-0.2, heard=text), **kw)


@pytest.mark.parametrize(
    "weak", [dict(spans=[]), dict(no_speech=0.8), dict(logprob=-2)]
)
def test_evidence(weak):
    rows = [observation("round", **weak)]
    assert speech.grade(unit(), rows)["passed"]
    assert not speech.grade(unit("round"), rows)["passed"]


def test_background():
    assert speech.grade(unit(), [observation(next(iter(reactions())))])["passed"]
    rows = [observation("round")]
    assert not speech.grade(unit(), rows)["passed"]
    assert speech.grade(dict(unit(), speech_check="allow_extra"), rows)["passed"]


@pytest.mark.parametrize("heard", ["", "one two", "mmm one two", "one two hmm"])
def test_a_hum_cannot_reject_a_take(heard):
    hum = speech.grade(unit("Mmm..."), [observation(heard)])
    assert hum["passed"] is (not heard)
    assert hum["unscored"] == ["Mmm..."]
    mixed = speech.grade(unit("Mmm...", "one two"), [observation(heard)])
    assert mixed["passed"] is bool(heard)
    assert mixed["transcript"] == heard


@pytest.mark.parametrize(
    "heard,passed",
    [
        ("One, TWO three four!", True),
        ("one too three four", True),
        ("one two uh three four", True),
        ("one two renettal three four", False),
        ("two one three four", False),
        ("one two three four five six", False),
        ("one two", False),
        ("", False),
    ],
)
def test_order_and_tolerance(heard, passed):
    assert (
        speech.grade(unit("one two", "three four"), [observation(heard)])["passed"]
        is passed
    )


def test_extra_and_missing_line():
    shot = dict(unit("one two three", "four"), speech_check="allow_extra")
    assert speech.grade(shot, [observation("zero one two three four five")])["passed"]
    assert not speech.grade(shot, [observation("one two three")])["passed"]


def test_unsegmented():
    text = "".join(chr(0x4E00 + i) for i in range(8))
    assert speech.grade(unit(text), [observation(text[:4] + " " + text[4:])])["passed"]
    assert not speech.grade(unit(text), [observation(text[::-1])])["passed"]


def test_languages_and_action_order():
    shot = unit("two", "one")
    shot["actions"] = [dict(id=i, duration_seconds=1) for i in ("a", "b")]
    shot["dialogue"][0].update(action_id="b", language="second")
    shot["dialogue"][1].update(action_id="a", language="first")
    assert [s["language"] for s in speech.windows(shot)] == ["first", "second"]
    assert speech.grade(shot, [observation("one"), observation("two")])["passed"]
    assert not speech.grade(shot, [observation("two"), observation("one")])["passed"]
    assert (
        max(
            s["end"] - s["start"]
            for s in speech.windows(dict(unit(), duration_seconds=65))
        )
        <= 30
    )


def test_worker_voice_and_language(monkeypatch):
    vad = Mock()
    whisper = MagicMock()
    monkeypatch.setitem(sys.modules, "silero_vad", vad)
    monkeypatch.setitem(sys.modules, "whisper", whisper)
    monkeypatch.setitem(
        sys.modules,
        "whisper.tokenizer",
        SimpleNamespace(TO_LANGUAGE_CODE={"test": "code"}),
    )
    monkeypatch.setattr(speech_worker, "samples", MagicMock())
    model = MagicMock()
    model.decode.return_value = SimpleNamespace(
        text="round", no_speech_prob=0.1, avg_logprob=-0.2
    )
    load = Mock(return_value=model)
    monkeypatch.setattr(speech_worker, "recognizer", load)
    device = SimpleNamespace(type="cpu")
    spec = dict(
        input="clip",
        model="weights",
        gate=True,
        slots=list(speech.windows(unit("round"))),
    )
    vad.get_speech_timestamps.return_value = []
    assert not speech_worker.listen(spec, device)[0]["heard"]
    load.assert_not_called()
    vad.get_speech_timestamps.return_value = [dict(start=0, end=8000)]
    assert speech_worker.listen(spec, device)[0]["heard"] == "round"
    assert whisper.DecodingOptions.call_args.kwargs["language"] == "code"
    model.detect_language.assert_not_called()
    model.detect_language.return_value = None, {"auto": 1}
    spec["slots"] = list(speech.windows(unit()))
    assert speech_worker.listen(spec, device)[0]["language"] == "auto"
    assert model.encoder.call_count == 2


@pytest.fixture
def configured(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("VIDEO_FACTORY_CONFIG", raising=False)
    write("factory.local.json", dict(speech_model="weights", python="worker"))
    (tmp_path / "weights").touch()
    return environment()


def test_cache_and_failure(tmp_path, configured, monkeypatch):
    src = tmp_path / "native"
    src.write_bytes(b"take")
    cache = Cache(tmp_path)
    fake = Mock(side_effect=RuntimeError("offline"))
    monkeypatch.setattr(hybrid, "worker", fake)
    report = speech.inspect(src, unit(), configured, cache)
    assert report["unavailable"] == "offline" and "passed" not in report

    def recognize(folder, name, cfg, source, output, **kw):
        assert cfg["device"] == "cpu" and kw["gate"]
        assert cfg["python"] == str(tmp_path / "worker")
        write(output, [observation("round")])

    fake.side_effect = recognize
    report = speech.inspect(src, unit("round"), configured, cache)
    assert report["passed"] and report["device_reason"]
    assert speech.inspect(src, unit("square"), configured, cache)["failed_must"]
    assert fake.call_count == 2
    src.write_bytes(b"another")
    assert speech.inspect(src, unit("round"), configured, cache)["passed"]
    assert fake.call_count == 3


def test_combined_rank(tmp_path, configured, monkeypatch):
    shot = dict(unit(), request=dict(settings=dict(seed=1)), checks=[{}])
    snapshot = dict(units=[shot], continuity=dict(mode="strict", limit=2))
    write("qa.json", dict(frames=20, fps=20, size=[64, 64], flags=[]))

    def render(current, i):
        write(f"native{i}", i)
        return str(i), dict(master=f"native{i}", qa="qa.json")

    def recognize(folder, name, cfg, source, output, **kw):
        write(output, [observation("" if read(source) == 1 else "round")])

    monkeypatch.setattr(hybrid, "worker", recognize)
    monkeypatch.setattr(
        continuity, "assess", lambda u, e, s, *a: (dict(blocked=False, incidents=[]), s)
    )
    monkeypatch.setattr(
        semantic,
        "inspect",
        lambda s, *a: dict(
            failed_must=int(s != "2"), failed_prefer=int(s == "2"), unavailable=None
        ),
    )
    src, entry, tail = generation.guarded(
        snapshot, shot, render, None, {}, tmp_path / "status.json"
    )
    assert src == tail == "1"
    assert entry["speech"]["passed"] and entry["continuity"]["blocked"]
    assert len(entry["attempts"]) == 3
    assert entry["attempts"][2]["speech"]["failed_must"] == 1


def test_surplus_speech_is_cut_only_at_pauses():
    spans = [[0.0, 1.0], [1.5, 3.0], [3.05, 4.0]]
    choices = removals(spans, 3)
    assert choices[0] == [spans[1], spans[2]]
    assert [spans[0]] in choices
    # Nothing separates the last two, and one second cannot hold ten words.
    assert [spans[2]] not in choices
    assert removals(spans, 10) == [[spans[0]]]
    assert removals(spans[:1], 1) == []


def test_removed_speech_becomes_room_tone():
    rate = 1000
    noise = np.random.default_rng(1).normal(0, 0.01, (4 * rate, 2)).astype(np.float32)
    voice = noise.copy()
    voice[1000:1500] += 0.5
    voice[2500:3000] += 0.5
    # The tail of a word fades into the pause and must not be looped.
    voice[1500:1700] += 0.1
    spans = [[1.0, 1.5], [2.5, 3.0]]
    result = speech.hush(voice, spans, [spans[1]], rate)
    assert (result[:1580] == voice[:1580]).all()
    assert np.abs(result[1700:]).max() < 0.06
    assert result[2500:3000].std() > 0.005
    crowded = [[0.0, 2.0], [2.2, 4.0]]
    assert speech.hush(voice, crowded, [crowded[1]], rate) is None


@pytest.mark.parametrize("found", [True, False])
def test_a_babbling_take_is_cleaned_before_a_retry(
    tmp_path, configured, monkeypatch, found
):
    shot = dict(unit("round"), request=dict(settings=dict(seed=1)))
    snapshot = dict(units=[shot], continuity=dict(mode="strict", limit=1))
    write("qa.json", dict(frames=20, fps=20, size=[64, 64], flags=[]))
    write("clean", "round")

    def render(current, i, master=None):
        write(f"native{i}", f"round babble number {i}")
        return str(master or i), dict(master=str(master or f"native{i}"), qa="qa.json")

    def recognize(folder, name, cfg, source, output, **kw):
        write(output, [observation(read(source))])

    monkeypatch.setattr(hybrid, "worker", recognize)
    monkeypatch.setattr(
        continuity, "assess", lambda u, e, s, *a: (dict(blocked=False, incidents=[]), s)
    )
    clean = Mock(return_value=("clean", [[1, 2]]) if found else None)
    monkeypatch.setattr(speech, "clean", clean)
    src, entry, _ = generation.guarded(
        snapshot, shot, render, None, {}, tmp_path / "status.json"
    )
    assert src == ("clean" if found else "0")
    assert entry["continuity"]["blocked"] is not found
    assert len(entry["attempts"]) == 2
    assert clean.call_count == (1 if found else 2)
    if found:
        assert entry["attempts"][-1]["cleaned"]
        assert entry["speech"]["removed"] == [[1, 2]]


def test_likely_cuts_are_heard_first():
    spans = [[i, i + 0.7] for i in range(6)]
    heard = [["come"] * 40, ["blah", "bla"], ["here"], ["now"], ["zzz"], ["please"]]
    script = ["come", "here", "now", "please"]
    choices = [[spans[0]], [spans[1]], [spans[1], spans[4]], [spans[2], spans[3]]]
    assert ranked(choices, spans, heard, script)[0] == [spans[1], spans[4]]
    assert ranked(choices, spans, heard, script, 1) == [[spans[1], spans[4]]]
    assert ranked(choices, spans, [list("abcdefghi")] * 6, script) == []
