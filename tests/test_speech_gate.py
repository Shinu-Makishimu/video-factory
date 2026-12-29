import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import numpy as np
import pytest

from video_factory import generation
from video_factory.postprocessing import Cache
from video_factory.qa import continuity, hybrid, semantic, speech, speech_worker
from video_factory.qa.speech_chain import ranked, reactions, removals, unmatched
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


@pytest.mark.parametrize("target", ["cpu", "cuda"])
def test_worker_voice_and_language(monkeypatch, target):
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
    device = SimpleNamespace(type=target)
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
    row = speech_worker.listen(spec, device)[0]
    assert row["heard"] == "round" and row["alone"] == ["round"]
    load.assert_called_once()
    assert model.decode.call_count == 2
    allowed = speech_worker.listen(dict(spec, allow_extra=True), device)[0]
    assert "alone" not in allowed and model.decode.call_count == 3
    assert whisper.DecodingOptions.call_args.kwargs["language"] == "code"
    assert whisper.DecodingOptions.call_args.kwargs["fp16"] is False
    whisper.log_mel_spectrogram.return_value.to.return_value.half.assert_not_called()
    model.detect_language.assert_not_called()
    model.detect_language.return_value = None, {"auto": 1}
    spec["slots"] = list(speech.windows(unit()))
    assert speech_worker.listen(spec, device)[0]["language"] == "auto"
    assert model.encoder.call_count == 3


@pytest.fixture
def configured(tmp_path, monkeypatch):
    monkeypatch.setattr(speech, "free_mib", lambda: 0)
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
    result = speech.hush(voice, crowded, [crowded[1]], rate)
    assert (result[:2080] == voice[:2080]).all()
    assert 0 < np.abs(result[2200:]).max() < 0.02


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


@pytest.mark.parametrize(
    "memory,expected", [("41", "cuda"), ("90\n40", "cpu"), ("N/A", "cpu"), ("", "cpu")]
)
def test_budget(tmp_path, monkeypatch, memory, expected):
    model = tmp_path / "weights"
    model.write_bytes(b"x")
    query = Mock(return_value=memory)
    monkeypatch.setattr(speech.subprocess, "check_output", query)
    assert speech.choose_device(model, dict(speech_reserve_mib=40))[0] == expected
    assert query.call_args.args[0][0] == "nvidia-smi"
    query.side_effect = FileNotFoundError
    assert speech.choose_device(model, {})[0] == "cpu"


@pytest.mark.parametrize("failure", [None, "oom", "invalid"])
def test_device_retry_and_reuse(tmp_path, configured, monkeypatch, failure):
    src = tmp_path / "take"
    src.touch()
    devices = []
    query = Mock(return_value=20000)
    monkeypatch.setattr(speech, "free_mib", query)

    def recognize(folder, name, cfg, source, output, **kw):
        devices.append(cfg["device"])
        if failure and cfg["device"] == "cuda":
            write(output, [])
            if failure == "oom":
                raise RuntimeError("oom")
        else:
            write(output, [observation("round")])

    monkeypatch.setattr(hybrid, "worker", recognize)
    cache = Cache(tmp_path)
    report = speech.inspect(src, unit("round"), configured, cache)
    assert devices == (["cuda", "cpu"] if failure else ["cuda"])
    assert report["device"] == devices[-1] and report["seconds"] >= 0
    assert report["passed"]
    query.return_value = 0
    configured["speech_reserve_mib"] = 30000
    assert speech.inspect(src, unit("round"), configured, cache)["device"] == "cache"
    query.assert_called_once()


def test_retry_after_isolate(tmp_path, configured, monkeypatch):
    shot = dict(unit("round"), request=dict(settings=dict(seed=1)))
    snapshot = dict(units=[shot], continuity=dict(mode="strict", limit=1))
    write("qa.json", dict(frames=20, fps=20, size=[64, 64], flags=[]))
    calls = []

    def render(current, i):
        calls.append("render")
        write(f"native{i}", i)
        return str(i), dict(master=f"native{i}", qa="qa.json")

    def recognize(folder, name, cfg, source, output, **kw):
        calls.append((name, cfg["device"]))
        if name == "speech":
            write(output, [observation("round" if read(source) else "round other")])
        elif cfg["device"] == "cuda":
            assert kw["batch_size"] == 4
            raise RuntimeError("no cuda build")
        else:
            assert kw["batch_size"] == 1
            write(output, dict(remove=[], spans=[], heard=""))

    monkeypatch.setattr(speech, "free_mib", Mock(side_effect=[0, 20000, 20000]))
    monkeypatch.setattr(hybrid, "worker", recognize)
    monkeypatch.setattr(
        continuity, "assess", lambda *a: (dict(blocked=False, incidents=[]), None)
    )
    generation.guarded(snapshot, shot, render, None, {}, tmp_path / "status.json")
    assert calls == [
        "render",
        ("speech", "cpu"),
        ("surplus", "cuda"),
        ("surplus", "cpu"),
        "render",
        ("speech", "cuda"),
    ]
    report = read(tmp_path / "attempts/0.json")[0]["speech"]["isolate"]
    assert report["device"] == "cpu" and report["seconds"] >= 0


def test_batch_keeps_window_sizes_and_order(monkeypatch):
    whisper, torch = MagicMock(), MagicMock()
    monkeypatch.setitem(sys.modules, "whisper", whisper)
    monkeypatch.setitem(sys.modules, "torch", torch)

    def tensor(value):
        return SimpleNamespace(to=lambda device: value)

    whisper.pad_or_trim.side_effect = lambda part, size: (part, size)
    whisper.log_mel_spectrogram.side_effect = lambda pair, bins: tensor(pair)
    torch.stack.side_effect = lambda items: tensor([item.to(None) for item in items])
    model = MagicMock()
    places = model.encoder.positional_embedding = list(range(1500))

    def decode(data, options):
        if isinstance(data, list):
            return [decode(item, options) for item in data]
        part, size = data
        assert len(model.encoder.positional_embedding) == size // 320
        return SimpleNamespace(text=part)

    model.decode.side_effect = decode
    parts = [(4, "a"), (4, "b"), (5, "c"), (30, "d"), (30, "e")]
    for size, count in [(1, 5), (4, 3)]:
        model.decode.reset_mock()
        assert list(speech_worker.readings(model, "cpu", "en", parts, size)) == list(
            "abcde"
        )
        assert model.decode.call_count == count
        assert model.encoder.positional_embedding is places
        assert whisper.DecodingOptions.call_args.kwargs == dict(
            language="en", without_timestamps=True, fp16=False, sample_len=160
        )


def test_rejected_before_models(tmp_path, configured, monkeypatch):
    shot = dict(unit(), request=dict(settings=dict(seed=1)), checks=[{}])
    snapshot = dict(units=[shot], continuity=dict(mode="strict", limit=0))
    monkeypatch.setattr(continuity, "assess", lambda *a: (dict(blocked=True), None))
    checks = Mock()
    monkeypatch.setattr(generation, "check_scene", checks)
    render = Mock(return_value=("clip", dict(qa="qa.json")))
    generation.guarded(snapshot, shot, render, None, {}, tmp_path / "status.json")
    checks.assert_not_called()


def test_single_rescue_reuses_clean_master(tmp_path, configured, monkeypatch):
    shot = dict(
        unit("round"), finish={}, models=[], request=dict(settings=dict(seed=1))
    )
    write("job.json", {})
    write("qa.json", dict(seconds=2, fps=24, flags=[]))
    write("native", "other")
    write("clean", "round")
    monkeypatch.setattr(
        generation, "plan", lambda p: dict(units=[shot], files={}, duration_seconds=2)
    )
    monkeypatch.setattr(continuity, "references", lambda u: [])
    monkeypatch.setattr(continuity, "assess", lambda *a: (dict(blocked=False), None))
    monkeypatch.setattr(generation, "verify_workers", lambda *a: None)
    generate = Mock(return_value=tmp_path / "native")
    monkeypatch.setattr(generation, "generate_scene", generate)
    monkeypatch.setattr(
        generation.postprocessing,
        "run",
        lambda *a, document: dict(final=document["source"], qa="qa.json"),
    )
    monkeypatch.setattr(generation, "review", lambda cache, current, src, entry: src)
    monkeypatch.setattr(
        speech, "clean", Mock(return_value=(tmp_path / "clean", [[1, 2]]))
    )

    def recognize(folder, name, cfg, source, output, **kw):
        write(output, [observation(read(source))])

    monkeypatch.setattr(hybrid, "worker", recognize)
    result = generation.execute("job.json", provider=Mock(), continuity_policy="strict")
    generate.assert_called_once()
    assert result["attempts"][-1]["cleaned"]
    assert result["master"] == str(tmp_path / "clean")


def test_beaten_visual_skips_speech(configured, monkeypatch):
    shot = dict(unit("round"), checks=[{}])
    listen = Mock()
    monkeypatch.setattr(speech, "inspect", listen)
    monkeypatch.setattr(
        semantic,
        "inspect",
        Mock(return_value=dict(failed_must=1, failed_prefer=0, unavailable=None)),
    )
    result = generation.check_scene("src", shot, {}, None, best=(1, 0))
    assert result["failed_must"] == 1
    listen.assert_not_called()


def test_isolate_restores_order_before_ranking(monkeypatch):
    vad = Mock()
    vad.get_speech_timestamps.return_value = [
        dict(start=a * 16000, end=b * 16000) for a, b in [(0, 1), (2, 4), (5, 6)]
    ]
    monkeypatch.setitem(sys.modules, "silero_vad", vad)
    monkeypatch.setitem(sys.modules, "whisper", MagicMock())
    monkeypatch.setitem(
        sys.modules, "whisper.tokenizer", SimpleNamespace(TO_LANGUAGE_CODE={})
    )
    audio = MagicMock()
    audio.__getitem__.side_effect = lambda key: key.stop
    monkeypatch.setattr(speech_worker, "samples", Mock(return_value=audio))
    monkeypatch.setattr(speech_worker, "recognizer", Mock())

    def readings(model, device, lang, parts, size):
        for seconds, cut in parts:
            yield "one" if seconds == 30 else str(cut)

    def rank(choices, spans, alone, script):
        assert alone == [["16000"], ["64000"], ["96000"]]
        return [[spans[2]], [spans[0]]]

    monkeypatch.setattr(speech_worker, "ranked", rank)
    monkeypatch.setattr(speech_worker, "readings", readings)
    spec = dict(input="take", model="weights", language="en", script="one")
    expected = speech_worker.isolate(spec, "cpu")
    assert expected["remove"] == [[5, 6]]
    assert speech_worker.isolate(dict(spec, batch_size=4), "cuda") == expected


def isolated(whole, *texts, length=0.8):
    return observation(
        whole,
        spans=[[i, i + length] for i in range(len(texts))],
        alone=list(texts),
        language="en",
    )


@pytest.mark.parametrize(
    "parts",
    [
        ["Bring the", "blue", "book", "home"],
        ["Bring the blue book home"],
        ["Bring the bl", "ue book ho", "me"],
        ["Bring the blue. " * 8, "Book home! " * 6],
        ["Brink the blue", "bookhome"],
    ],
)
def test_joined_readings(parts):
    shot = unit("Bring the blue", "book home")
    whole = "Bring the blue book home"
    assert speech.grade(shot, [isolated(whole, *parts)])["passed"]
    row = isolated(whole, "garlap", *parts, "frabble")
    result = speech.grade(shot, [row])
    assert not result["passed"]
    assert result["extra"] == [
        [0, 0.8, "garlap"],
        [len(parts) + 1, len(parts) + 1.8, "frabble"],
    ]
    assert result["changes"][0]["kind"] == "insert"


def test_extra_between_lines():
    shot = unit("Wait here", "See you")
    for line in shot["dialogue"]:
        line["language"] = "en"
    row = isolated("Wait here See you", "Wait hear", "garble. " * 12, "Sea you")
    result = speech.grade(shot, [row])
    assert result["extra"] == [[1, 1.8, "garble"]]
    assert speech.grade(dict(shot, speech_check="allow_extra"), [row])["passed"]


def test_short_voice_and_silence():
    row = isolated("stay", "stay", "mmm", length=0.35)
    result = speech.grade(unit("stay"), [row])
    assert result["passed"] and result["notes"] == [[1, 1.35, "mmm"]]
    assert speech.grade(unit(), [isolated("crunch", "crunch", length=0.3)])["passed"]
    assert not speech.grade(unit(), [isolated("", "", length=0.7)])["passed"]
    assert not speech.grade(unit(), [isolated("", "huh", "zzz", length=0.35)])["passed"]


@pytest.mark.parametrize(
    "whole", ["Bring the blue book", "Bring the blue book go garble"]
)
def test_missing_short_line_cannot_be_cut(monkeypatch, whole):
    shot = unit("Bring the blue book", "Go")
    row = isolated(whole, "Bring the blue book", "garble")
    report = speech.grade(shot, [row])
    assert not report["passed"] and report["extra"] == [[1, 1.8, "garble"]]
    assert not report["span_complete"] and not report["transcript_exact"]
    report.update(unavailable=None, failed_must=1)
    search = Mock()
    monkeypatch.setattr(speech, "isolate", search)
    assert speech.clean(None, shot, {}, None, evidence=report) is None
    search.assert_not_called()


@pytest.mark.parametrize(
    "after,accepted",
    [
        (isolated("keep the blue book", "keep the blue book"), True),
        (isolated("keep the blue book", "keep the blue book", "frabble"), False),
        (isolated("keep the blue brook", "keep the blue book"), False),
    ],
)
def test_clean_verifies_encoded_audio(
    configured, tmp_path, monkeypatch, after, accepted
):
    shot = unit("keep the blue book")
    src = tmp_path / "raw"
    src.write_bytes(b"raw")
    before = isolated("keep the blue book", "garble", "keep to blue book", "frabble")
    calls = []

    def recognize(folder, name, cfg, source, output, **kw):
        calls.append(name)
        write(output, [before if source == src else after])

    def encode(path, *args):
        path.write_bytes(b"encoded")
        return path

    monkeypatch.setattr(hybrid, "worker", recognize)
    monkeypatch.setattr(hybrid, "pcm", Mock(return_value=np.zeros((192000, 2))))
    monkeypatch.setattr(speech.media, "ff", encode)
    result = speech.clean(src, shot, configured, Cache(tmp_path))
    assert bool(result) is accepted
    if result:
        assert result[1] == [[0, 0.8], [2, 2.8]]
    assert calls == ["speech", "speech"]


@pytest.mark.parametrize("tail", ["silver meadow", "", "Open the window."])
def test_sparse_span_retry(tail):
    original = "Open the window. " * 6
    spans = [[0, 0.5], [1, 5.8]]
    detect = Mock(return_value=[dict(start=0, end=25600), dict(start=30400, end=76800)])
    read = Mock(side_effect=[["Today", original], ["Open the window", tail]])
    refined, alone = speech_worker.refine(spans, read, detect)
    detect.assert_called_once_with(16000, 92800)
    if tail == "silver meadow":
        assert refined == [[0, 0.5], [1, 2.6], [2.9, 5.8]]
        assert alone == ["Today", "Open the window", tail]
        row = observation("Today open the window", spans=refined, alone=alone)
        assert speech.grade(unit(row["heard"]), [row])["extra"] == [[2.9, 5.8, tail]]
    else:
        assert (refined, alone) == (spans, ["Today", original])


def test_sparse_retry_bounded():
    detect = Mock(
        return_value=[dict(start=i * 16000, end=i * 16000 + 8000) for i in range(6)]
    )
    read = Mock(
        side_effect=[
            ["short", "one two three four five six seven"],
            ["first", "next", "last"],
        ]
    )
    spans, texts = speech_worker.refine([[0, 6], [7, 10]], read, detect)
    assert len(spans) == len(texts) == 4
    assert spans[2][1] == 6 and spans[-1] == [7, 10]
    detect.assert_called_once()


def test_missing_piece_and_unrelated_voice():
    whole = "Pick up the box"
    row = isolated(whole, "Pick", "upper terrace", "us", "the box")
    row["spans"] = [[0, 0.5], [0.6, 2.2], [2.3, 2.7], [3, 4]]
    report = speech.grade(unit(whole), [row])
    assert not report["span_complete"] and report["transcript_exact"]
    assert report["extra"] == [[0.6, 2.2, "upper terrace"]]
    assert not report["passed"]


@pytest.mark.parametrize(
    "part", ["wood land open the window", "open the window woodland"]
)
def test_glued_is_advisory(part):
    whole = "Open the window"
    report = speech.grade(unit(whole), [isolated(whole, part)])
    assert report["passed"] and not report["needs_review"]
    assert report["glued"] == [[0, 0.8, "woodland"]]
    assert "glued" not in speech.grade(
        unit(whole), [isolated(whole, "orchard " + whole)]
    )


def test_long_edges_around_short_line():
    row = isolated("Return", "Woodland return mountain")
    report = speech.grade(unit("Return"), [row])
    assert report["passed"]
    assert report["glued"] == [[0, 0.8, "woodland"], [0, 0.8, "mountain"]]


def test_protect_only_similar_missing_piece():
    row = isolated("Pack up parcels", "Pack", "us", "upper terrace", "um", "parcels")
    report = speech.grade(unit(row["heard"]), [row])
    assert report["extra"] == [[2, 2.8, "upper terrace"]]


def test_short_opening_note():
    row = isolated("Open the window", "Visit the garden", "Open the window")
    row["spans"][0][1] = 0.25
    report = speech.grade(unit(row["heard"]), [row])
    assert report["passed"] and report["notes"] == [[0, 0.25, "visit the garden"]]


def test_misheard_line_with_a_prefix_is_kept():
    skipped, _, glued = unmatched(
        ["open", "window", "come", "inside"], ["brumtasilopenwindaw", "comeinside"]
    )
    assert not skipped
    assert glued and glued[0][0] == 0
