from video_factory.continuity import bindings
from video_factory.continuity.sections import compose


def scene(**changes):
    line = dict(speaker="robot", language="English", text="Good morning.")
    return dict(
        dict(
            duration_seconds=5.0,
            starting_frame=dict(strategy="provided"),
            references=[
                dict(asset="a", role="character", description="robot, tin"),
                dict(asset="b", role="character", description="robot, side view"),
                dict(asset="c", role="prop", description="lamp, green"),
            ],
            characters=dict(
                robot=dict(reference_assets=["a", "b"], appearance="tin robot"),
                radio=dict(reference_assets=[], appearance="a voice on the air"),
            ),
            actions=[
                dict(id="x", action="It waves", duration_seconds=5.0, _speech=line)
            ],
            speech_direction=True,
        ),
        **changes,
    )


def test_every_picture_voice_and_line_is_named_once():
    data = scene()
    text = compose(data, bindings(data), dict(robot="voice.wav"))
    assert "<Subject 1> is robot, tin robot, from <Picture 2>: character - " in text
    assert "<Subject 1> is also shown in <Picture 3>: character - " in text
    assert "<Subject 2> is from <Picture 4>: prop - " in text
    assert "radio is heard but never visible" in text
    assert text.count("<d>[English] Good morning.</d>") == 1
    assert "identity from <Audio 1>, " in text
    assert "says exactly, <d>[English] Good morning.</d>" in text
    assert "only if the design has a mouth" in " ".join(text.split())


def test_silent_and_unseen_takes_ask_for_no_mouth():
    silent = scene(actions=[dict(id="x", action="It waves", duration_seconds=5.0)])
    text = compose(silent, bindings(silent), {})
    assert "Nobody speaks." in text
    assert "mouth" not in text
    unseen = scene()
    unseen["actions"][0]["_speech"]["speaker"] = "radio"
    text = compose(unseen, bindings(unseen), {})
    assert "radio (S1), natural, says exactly, <d>" in text
    assert "Meanwhile <Subject 1> only listens" in text
    assert "mouth" not in text


def test_no_instruction_follows_the_last_line():
    data = scene(
        constraints=["Same set for the whole take"],
        negative_instructions=["cuts"],
        props=dict(lamp="off"),
    )
    body = compose(data, bindings(data), {}).split("detailed_description:")[1]
    after = body.split("</d>")[-1].split("overall_soundscape")[0]
    assert after.strip() == "Then <Subject 1> falls silent."
    assert "At the end the lamp is off." in body
