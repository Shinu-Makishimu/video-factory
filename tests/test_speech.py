from video_factory.qa.speech import compare, words


def test_apostrophes_and_question_boundary():
    assert words("don\u2019t") == words("don't") == words("dont")
    assert words("Ready?Go") == ["ready", "go"]


def test_transcript():
    scene = dict(
        id="scene",
        actions=[dict(id="a", duration_seconds=3), dict(id="b", duration_seconds=1)],
        dialogue=[
            dict(action_id="b", text="Goodbye!"),
            dict(action_id="a", text="It's time."),
        ],
    )
    assert not compare(scene, "ITS time goodbye")["needs_review"]
    result = compare(scene, "Its time time")
    assert result["script"][1]["start"] == 3
    assert result["changes"] == [
        dict(kind="replace", expected=["goodbye"], heard=["time"], lines=[1])
    ]
    assert compare(scene, "its time time goodbye")["changes"][0]["kind"] == "insert"
    assert compare(scene, "goodbye")["changes"][0]["kind"] == "delete"
    assert compare(dict(id="silent"), "extra")["needs_review"]


def test_audit(tmp_path, monkeypatch):
    import sys
    from unittest.mock import Mock

    import pytest

    from video_factory.qa import speech
    from video_factory.storage import digest, write

    monkeypatch.setattr(speech, "environment", lambda: dict(runs=tmp_path))
    model = Mock()
    monkeypatch.setitem(sys.modules, "faster_whisper", model)
    model.WhisperModel.return_value.transcribe.return_value = (
        [Mock(text="Hello")],
        None,
    )
    root = tmp_path / ("a" * 32)
    source = tmp_path / "scenario.json"
    write(tmp_path / "tokenizer.json", {})
    write(
        source,
        dict(scenes=[dict(id="first", actions=[], dialogue=[dict(text="Hello!")])]),
    )
    write(root / "plan.json", dict(source=str(source), scenario_sha256=digest(source)))
    write(root / "status.json", dict(status="completed", final="video.mp4"))
    assert not speech.audit(root.name, tmp_path)["needs_review"]
    assert model.WhisperModel.call_args.kwargs["local_files_only"]
    write(source, dict(scenes=[dict(id="cut", finish=dict(source="master.mov"))]))
    write(root / "plan.json", dict(source=str(source), scenario_sha256=digest(source)))
    report = speech.audit(root.name, tmp_path)["reports"][0]
    assert report["transcript"] == "Hello"
    assert report["needs_review"] and report["reason"] == "unknown_script"
    write(source, {})
    with pytest.raises(ValueError, match="changed"):
        speech.audit(root.name, tmp_path)
