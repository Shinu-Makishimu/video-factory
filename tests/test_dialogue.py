import pytest

from video_factory.providers.h3 import PROFILE, compile_clips


def clips(**kw):
    line = dict(
        speaker="guide", text="Good evening.", language="English", action_id="talk"
    )
    line.update(kw)
    scene = dict(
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
    return compile_clips(
        scene,
        {"start": "frame.png"},
        dict(PROFILE["generation"], width=160, height=96, seed=1),
    )


def test_whole_line():
    a, b = clips()
    assert [a["keep_frames"], b["keep_frames"]] == [360, 240]
    assert "Good evening." not in a["settings"]["prompt"]
    assert b["settings"]["prompt"].count("Good evening.") == 1
    assert "From 0 to 8 seconds: Turn" in b["settings"]["prompt"]


@pytest.mark.parametrize(
    "bad", [dict(action_id="missing"), dict(speaker="other"), dict(text="Turn")]
)
def test_invalid_bindings(bad):
    with pytest.raises(ValueError):
        clips(**bad)
