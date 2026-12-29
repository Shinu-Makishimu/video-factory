from copy import deepcopy
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

from video_factory import generation
from video_factory.configuration import check
from video_factory.director import (
    cast_pictures,
    load,
    orders,
    portraits,
    produce,
    review,
    scenario,
)
from video_factory.director import storyboard as board
from video_factory.director import voices as casting
from video_factory.director.compiler import decorated
from video_factory.director.overlays import artwork, composite, font_path
from video_factory.director.props import anonymous
from video_factory.director.restore import relit, restore
from video_factory.director.sheet import sheet
from video_factory.generation import anchored, preceding
from video_factory.images import read_image, write_image
from video_factory.planner import plan
from video_factory.postprocessing import Cache, media
from video_factory.providers.h3 import check_resolved, without_pictures
from video_factory.storage import environment, read, write

ROOT = Path(__file__).parents[1]


@pytest.fixture
def doc(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("VIDEO_FACTORY_CONFIG", raising=False)
    for name in ("robot", "robot-painted", "yard"):
        Image.new("RGB", (64, 64), "gray").save(name + ".png")
    return {
        "direction": 1,
        "title": "Yard",
        "seed": 5,
        "style": "paper model",
        "cast": {
            "robot": {
                "look": "tin robot",
                "voice": "low",
                "picture": "robot.png",
                "looks": {
                    "painted": {"look": "green robot", "picture": "robot-painted.png"}
                },
            },
            "bird": {"look": "paper bird"},
        },
        "places": {"yard": {"look": "a yard", "picture": "yard.png"}},
        "props": {"box": {"look": "one box", "starts": "closed"}},
        "setups": {
            "wide": {"place": "yard", "camera": "locked wide shot"},
            "close": {"place": "yard", "camera": "locked close shot"},
        },
        "shots": [
            {
                "id": "open",
                "setup": "wide",
                "cast": ["robot", "bird"],
                "props": ["box"],
                "start": {"show": "robot beside a closed box"},
                "end": {
                    "show": "the box is open",
                    "check": [{"ask": "Is the box open?", "is": True}],
                },
                "beats": [
                    {"do": "Robot lifts the lid", "change": {"box": "open"}},
                    {
                        "do": "Robot nods",
                        "say": {"who": "robot", "text": "There it is"},
                    },
                ],
            },
            {
                "id": "look",
                "setup": "wide",
                "cast": ["robot"],
                "props": ["box"],
                "beats": [{"do": "Robot looks inside", "seconds": 4}],
                "check": [{"ask": "How many robots?", "is": 1, "at": "all"}],
            },
            {
                "id": "stay",
                "setup": "wide",
                "cast": ["robot"],
                "beats": [{"do": "Robot waits", "seconds": 7}],
                "check": [{"ask": "How many robots?", "is": 1, "at": 2}],
            },
        ],
    }


def compiled(doc):
    write("film.json", doc)
    loaded = load("film.json")
    shots, notes = review(loaded)
    return loaded, shots, notes


def frames(keys):
    result = {}
    for name in keys:
        Image.new("RGB", (1024, 576)).save(name + ".png")
        result[name] = name + ".png"
    return result


def test_scenario_plans_offline(doc):
    loaded, shots, _ = compiled(doc)
    keys = orders(loaded, shots)
    assert list(keys) == ["set.wide", "open.start", "open.end"]
    assert keys["open.start"]["base"] == "set.wide"
    assert keys["open.end"]["base"] == "open.start"
    v4 = scenario(loaded, shots, frames(keys))
    assert all(s["speech_check"] == "script" for s in v4["scenes"])
    check(v4)
    write("job.json", v4)
    first, second, third = plan("job.json")["units"]
    assert first["dialogue"] == v4["scenes"][0]["dialogue"]
    assert third["speech_check"] == "script"
    settings = first["request"]["settings"]
    assert settings["image_prompt_type"] == "SE"
    assert settings["image_end"].endswith("open.end.png")
    assert "<Picture 3>: character" in settings["prompt"]
    # The end picture must be the last visible frame, not hidden in padding.
    assert "keep_frames" not in first["request"]
    assert second["request"]["settings"]["image_start"].endswith("open.end.png")
    assert not second["previous_frame"]
    assert third["previous_frame"]
    assert (
        third["request"]["keep_frames"] + 1
        == (third["request"]["settings"]["video_length"])
    )
    assert first["held_camera"]
    assert first["lasting"] == "review"
    assert second["lasting"] == third["lasting"] == "strict"
    box, count, backdrop, listener = first["checks"]
    assert listener["is"] is False and len(listener["at"]) == 2
    assert box == {"ask": "Is the box open?", "is": True, "at": "end"}
    assert (
        count["is"] == 2 and count["up_to"] and count["at"] == backdrop["at"] == "all"
    )


def test_sound_first_is_opt_in(doc):
    doc.update(dialogue="sound_first", draft_limit=3)
    loaded, shots, _ = compiled(doc)
    data = scenario(loaded, shots, frames(orders(loaded, shots)))
    write("job.json", data)
    first, *rest = plan("job.json")["units"]
    request = first["request"]
    assert request["sound_first"]["limit"] == 3
    assert "says exactly" in request["settings"]["prompt"]
    assert (
        "is speaking with natural lip movements synchronized"
        in request["sound_first"]["prompt"]
    )
    assert all("sound_first" not in u["request"] for u in rest if not u["dialogue"])


def test_a_shot_goes_on_after_a_closer_one(doc):
    close = dict(
        id="detail",
        setup="close",
        cast=["robot"],
        start={"show": "the robot, close"},
        beats=[{"do": "Robot blinks", "seconds": 5}],
    )
    doc["shots"].insert(2, close)
    loaded, shots, notes = compiled(doc)
    assert shots[3]["continued"] == "look"
    assert shots[1]["checks"][-1]["weight"] == "must"
    assert "shot stay: continues from the last frame of look" in notes
    keys = orders(loaded, shots)
    write("job.json", scenario(loaded, shots, frames(keys)))
    snapshot = plan("job.json")
    stay = snapshot["units"][3]
    assert stay["previous_scene"] == "look" and stay["depends_on"] == ["look"]
    finished = ["open.mp4", "look.mp4", "detail.mp4"]
    assert preceding(snapshot, stay, finished) == "look.mp4"


def test_a_continued_shot_gets_its_background_back(doc, tmp_path):
    loaded, shots, _ = compiled(doc)
    keys = orders(loaded, shots)
    write("job.json", scenario(loaded, shots, frames(keys)))
    assert plan("job.json")["units"][2]["background"].endswith("set.wide.png")
    doc["shots"][0]["beats"][0]["camera"] = "circles the robot"
    loaded, shots, _ = compiled(doc)
    v4 = scenario(loaded, shots, frames(orders(loaded, shots)))
    assert "background" not in v4["scenes"][2]

    base = np.full((180, 320, 3), 90, np.uint8)
    filmed = base + np.random.default_rng(3).integers(0, 7, base.shape, np.uint8)
    filmed[60:140, 140:190] = (20, 40, 200)
    write_image(tmp_path / "set.png", base)
    write_image(tmp_path / "last.png", filmed)
    cache = Cache(tmp_path / "stages")
    path = anchored(cache, tmp_path / "last.png", tmp_path / "set.png")
    result = read_image(path)
    assert (result[:, :90] == 90).all() and result[100, 165, 2] > 180


def test_a_new_start_may_not_silently_reset_the_scene(doc):
    doc["shots"][2]["start"] = {"show": "robot in a new pose"}
    with pytest.raises(ValueError, match="throws away where look ended"):
        compiled(doc)
    doc["shots"][2]["start"]["cut"] = True
    assert compiled(doc)[1][2]["continued"] is None


def test_a_moving_camera_and_a_new_light(doc):
    doc["setups"]["wide"]["light"] = "noon"
    doc["shots"][1]["beats"][0]["camera"] = "circles the robot"
    doc["shots"][1]["light"] = "noon turns into dusk"
    loaded, shots, _ = compiled(doc)
    still, moving, _ = scenario(loaded, shots, frames(orders(loaded, shots)))["scenes"]
    assert still["lighting"] == "noon" and still["camera"] == "locked wide shot"
    assert moving["lighting"] == "noon turns into dusk"
    assert "locked" not in moving["camera"]
    assert not any("same camera" in c for c in moving["constraints"])


def test_lasting_follows_this_shot_only(doc):
    doc["shots"][0]["light"] = "dusk"
    doc["shots"][1]["beats"][0]["camera"] = "pull back"
    doc["shots"][2]["set_change"] = True
    loaded, shots, _ = compiled(doc)
    write("job.json", scenario(loaded, shots, frames(orders(loaded, shots))))
    first, second, third = plan("job.json")["units"]
    assert "lasting" not in first and "lasting" not in second
    assert "background" not in third and third["lasting"] == "review"


def test_a_short_take_with_a_short_line_is_noted(doc):
    doc["shots"][0]["beats"][0]["seconds"] = 4
    assert any("invented words" in n for n in compiled(doc)[2])
    doc["shots"][0]["beats"][0]["seconds"] = 9
    assert not any("invented words" in n for n in compiled(doc)[2])


def test_previous_scene_has_to_come_earlier(doc):
    loaded, shots, _ = compiled(doc)
    v4 = scenario(loaded, shots, frames(orders(loaded, shots)))
    v4["scenes"][2]["previous_scene"] = "stay"
    write("job.json", v4)
    with pytest.raises(ValueError, match="an earlier scene"):
        plan("job.json")


def test_unscripted_voices(doc):
    doc["shots"][0]["allow_unscripted"] = True
    loaded, shots, _ = compiled(doc)
    scene = scenario(loaded, shots, frames(orders(loaded, shots)))["scenes"][0]
    assert scene["speech_check"] == "allow_extra"
    assert scene["dialogue"] and not scene["speech_direction"]


def test_state_carries_between_shots(doc):
    _, shots, _ = compiled(doc)
    assert shots[0]["before"] == {"box": "closed"}
    assert shots[0]["beats"][0]["transitions"] == {
        "box": {"from": "closed", "to": "open"}
    }
    assert shots[1]["before"] == {"box": "open"}
    assert shots[0]["after"] == shots[1]["after"] == {"box": "open"}
    assert shots[2]["after"] == {}


def test_prop_checks_follow_actual_frame_dependencies(doc):
    first, second, third = doc["shots"]
    first["end"].pop("check")
    third.update(start=dict(show="later", cut=True), props=["box"])
    _, shots, _ = compiled(doc)
    # The second shot takes a keyframe, the third has a cut.
    question = {"ask": "Is the box open?", "is": True, "at": "end", "weight": "prefer"}
    assert shots[0]["checks"] == [question]
    assert shots[1]["checks"] == [*second["check"], question]
    assert shots[2]["checks"] == [*third["check"], question]
    del first["end"]
    _, shots, _ = compiled(doc)
    assert shots[0]["checks"] == [dict(question, weight="must")]


def test_direction_without_changes_and_repeated_check(doc):
    first, second, _ = doc["shots"]
    first["beats"] = [{"do": "Robot waits"}]
    first["end"] = dict(
        show="closed box", check=[{"ask": "Is the box closed?", "is": True}]
    )
    first["check"] = [{"ask": "Is the box closed?", "is": True, "weight": "prefer"}]
    loaded, shots, _ = compiled(doc)
    assert shots[0]["checks"] == [dict(first["end"]["check"][0], at="end")]
    assert shots[1]["checks"][-1]["ask"] == "Is the box closed?"

    def request():
        loaded, shots, _ = compiled(doc)
        write("job.json", scenario(loaded, shots, frames(orders(loaded, shots))))
        return plan("job.json")["units"][1]["request"]

    before = request()
    second["check_props"] = False
    assert request() == before


@pytest.mark.parametrize("at", [None, "all", "start", 1])
def test_authored_end_question_wins(doc, at):
    manual = {"ask": "Is THE box still open ?", "is": True, "weight": "prefer"}
    if at is not None:
        manual["at"] = at
    doc["shots"][1]["check"] = [manual]
    checks = compiled(doc)[1][1]["checks"]
    assert checks[0] == manual
    assert len(checks) == (1 if at in (None, "all") else 2)


def test_prop_lint_and_opt_out(doc):
    second = doc["shots"][1]
    for name, state in [("key", "in a hand outside the frame"), ("pin", "ready")]:
        doc["props"][name] = dict(look=name, starts=state)
        second["props"].append(name)
    _, shots, notes = compiled(doc)
    assert len(shots[1]["checks"]) == 2
    assert any("shot look: prop key" in n and "visible" in n for n in notes)
    assert any("shot look: prop pin" in n and "visual" in n for n in notes)
    second["check_props"] = False
    _, shots, notes = compiled(doc)
    assert shots[1]["checks"] == second["check"]
    assert any("prop box" in n and "check_props" in n for n in notes)


def test_prop_questions_do_not_name_characters(doc):
    cast = ["guard", "old_man", "man"]
    for state, expected in [
        ("in the guard's hands", "in somebody's hands"),
        ("beside old man", "beside somebody"),
        ("next to the man on the desk", "next to somebody on the desk"),
        ("in the guardroom", "in the guardroom"),
    ]:
        assert anonymous(state, cast) == expected
    name = next(iter(doc["cast"]))
    doc["props"]["box"]["starts"] = f"in the {name}'s hands"
    doc["shots"][0].pop("end")
    doc["shots"][0]["beats"] = [{"do": "Robot waits"}]
    _, shots, _ = compiled(doc)
    assert shots[0]["checks"][-1]["ask"] == "Is the box in somebody's hands?"


def test_idle_props_are_checked_but_not_prompted(doc):
    first, second, _ = doc["shots"]
    first.pop("end")
    first["beats"] = [{"do": "Robot waits"}]
    second["beats"] = [
        {"do": "Lift the lid", "change": {"box": "open"}},
        {"do": "Lower the lid", "change": {"box": "closed"}},
    ]
    doc["props"]["lamp"] = dict(look="a brass lamp", starts="on the desk")
    second["props"].append("lamp")
    _, shots, _ = compiled(doc)
    assert shots[1]["after"] == {"box": "closed", "lamp": "on the desk"}
    assert shots[1]["checks"][-1]["ask"] == "Is the brass lamp on the desk?"
    wait, move, last = prompts(doc)
    # Naming an idle prop tempts the model to use it.
    told = wait + move + last
    assert "box stays" not in told and "lamp stays" not in told
    assert "Perform only the listed actions" in wait and "Lift the lid" not in wait
    assert "At the end the box is closed" in move
    assert "clothing for the whole take, except" in move


@pytest.mark.parametrize("continued", [True, False])
def test_failed_prop_on_selected_take(doc, tmp_path, monkeypatch, continued):
    if not continued:
        doc["shots"].pop()
    checks = compiled(doc)[1][1]["checks"]
    unit = dict(id="look", request=dict(settings=dict(seed=1)), checks=checks)
    snapshot = dict(units=[unit], continuity=dict(mode="strict", limit=1))
    write("qa.json", dict(frames=20, fps=20, size=[64, 64], flags=[]))
    monkeypatch.setattr(generation, "environment", lambda: dict(vision_model="fake"))
    monkeypatch.setattr(
        generation.continuity,
        "assess",
        lambda u, e, s, *a: (dict(blocked=False, incidents=[]), s),
    )

    def render(current, attempt):
        path = tmp_path / str(attempt)
        path.write_text(str(attempt))
        return path, dict(id="look", qa="qa.json")

    def sample(src, questions, *args):
        count = 2 if continued and src.name == "0" else 1
        monkeypatch.setattr(
            board.semantic,
            "ask",
            lambda *a, **kw: [
                dict(answer=count, reason="Counted robots"),
                dict(answer=False, reason="Closed lid"),
            ],
        )
        return board.semantic.verify([], questions)

    monkeypatch.setattr(board.semantic, "sample", sample)
    src, entry, tail = generation.guarded(
        snapshot, unit, render, None, {}, tmp_path / "status.json"
    )
    assert src == tail and src.name == ("1" if continued else "0")
    assert len(entry["attempts"]) == (2 if continued else 1)
    assert entry["continuity"]["blocked"] is continued
    failed = produce.failed_checks(dict(scenes=[entry]), "open")
    assert failed == produce.failed_checks(entry, "look")
    assert [r["reason"] for r in failed["look"]] == ["Closed lid"]


def test_look_replaces_picture_and_speaker(doc):
    doc["shots"][0]["wear"] = {"robot": "painted"}
    loaded, shots, _ = compiled(doc)
    keys = orders(loaded, shots)
    assert keys["open.start"]["refs"][0].endswith("robot-painted.png")
    v4 = scenario(loaded, shots, frames(keys))
    assert v4["scenes"][0]["dialogue"][0]["speaker"] == "robot_painted"
    assert v4["characters"]["robot_painted"]["appearance"] == "green robot. Voice: low"
    assert v4["scenes"][1]["cast"] == ["robot"]


@pytest.mark.parametrize(
    "path, value, message",
    [
        (("shots", 0, "setup"), "none", "unknown setup"),
        (("shots", 0, "beats", 0, "change"), {"box": "closed"}, "already"),
        (("shots", 0, "beats", 0, "change"), {"lamp": "on"}, "not a prop"),
        (("shots", 0, "cast"), ["bird"], "speaker robot"),
        (("shots", 0, "wear"), {"bird": "red"}, "no look"),
        (("shots", 1, "setup"), "close", "this setup is new"),
        (("shots", 1, "id"), "open", "duplicate"),
        (("shots", 1, "beats", 0, "seconds"), 20, None),
        (("shots", 2, "check", 0, "at"), 60, "outside the shot"),
        (("shots", 0, "start", "from"), "stay.end", "no earlier keyframe"),
    ],
)
def test_logic_errors(doc, path, value, message):
    bad = deepcopy(doc)
    node = bad
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    if message is None:
        compiled(bad)
        return
    with pytest.raises(ValueError, match=message):
        compiled(bad)


def test_episode_shares_a_library(doc, tmp_path):
    (tmp_path / "series").mkdir()
    (tmp_path / "robot.png").rename(tmp_path / "series" / "robot.png")
    shared = {k: doc.pop(k) for k in ("cast", "places", "props", "setups", "style")}
    shared["cast"]["robot"].pop("looks")
    shared["places"]["yard"].pop("picture")
    write("series/library.json", shared)
    doc["library"] = "series/library.json"
    doc["cast"] = {"bird": {"look": "blue paper bird"}}
    loaded, shots, _ = compiled(doc)
    assert loaded["cast"]["bird"]["look"] == "blue paper bird"
    assert loaded["cast"]["robot"]["picture"].endswith("robot.png")
    assert len(shots) == 3
    write("series/library.json", dict(shared, shots=[]))
    with pytest.raises(ValueError, match="not shots"):
        compiled(doc)


def test_missing_picture(doc):
    doc["cast"]["robot"]["picture"] = "none.png"
    with pytest.raises(ValueError, match="Missing files"):
        compiled(doc)


def test_rushed_line(doc):
    doc["shots"][0]["beats"][1].update(
        seconds=1, say={"who": "robot", "text": "one two three four five six"}
    )
    with pytest.raises(ValueError, match="too many words"):
        compiled(doc)


class Painter:
    def __init__(self):
        self.jobs = []

    def submit(self, kind, settings, folder, mode):
        path = folder / "opening.png"
        if not path.exists():
            self.jobs.append(settings)
            Image.new("RGB", (32, 32), (len(self.jobs), 0, 0)).save(path)
        return path


def answers(*passed):
    return [dict(passed=p, weight="must", ask="?", reason="r") for p in passed]


def test_keyframe_retakes_keep_best(tmp_path, monkeypatch):
    replies = iter([answers(False, False), answers(True, False), answers(False, False)])
    monkeypatch.setattr(board.semantic, "verify", lambda *a, **k: next(replies))
    order = {
        "a": dict(refs=[], base=None, prompt="x", check=[{"ask": "?", "is": True}])
    }
    painter = Painter()
    args = (order, (32, 32), 1, 3, tmp_path / "k", tmp_path, {"vision_model": "m"})
    _, rows = board.storyboard(painter, *args)
    assert rows[0]["take"] == 1 and rows[0]["ok"] is False
    assert len({j["seed"] for j in painter.jobs}) == 3
    # Pictures and answers are both reused, so no reply is requested again.
    _, again = board.storyboard(painter, *args)
    assert again[0]["path"] == rows[0]["path"] and len(painter.jobs) == 3


def test_identity_retakes_and_cache(doc, tmp_path, monkeypatch):
    calls = []

    def ask(images, questions, **options):
        calls.append(images)
        return [dict(answer=len(calls) == 1, reason="different colours")]

    monkeypatch.setattr(board.semantic, "ask", ask)
    painter = Painter()
    refs = {"actor": dict(picture="robot.png")}
    order = dict(refs=[], base=None, prompt="x", check=[], identities=refs)
    args = (painter, {"a": order}, (32, 32), 1, 3, tmp_path / "k", tmp_path)
    config = dict(vision_model="local")
    _, rows = board.storyboard(*args, config)
    assert not calls and rows[0]["ok"] is None
    assert read("storyboard.json")[0]["identities"] == refs
    write("factory.local.json", dict(config, check_identity=True))
    _, rows = board.storyboard(*args, environment())
    assert rows[0]["take"] == 1 and rows[0]["ok"]
    assert rows[0]["answers"][0]["character"] == "actor"
    assert len(calls) == len(painter.jobs) == 2
    assert calls[0][0] == "robot.png"
    board.storyboard(*args, environment())
    assert len(calls) == 2
    Image.new("RGB", (32, 32), "blue").save("robot.png")
    board.storyboard(*args, environment())
    assert len(calls) == 3
    write("factory.local.json", dict(check_identity="false"))
    with pytest.raises(ValueError, match="check_identity"):
        environment()


def test_identity_supplied_frame(doc, tmp_path, monkeypatch):
    doc["shots"][0].update(wear={"robot": "painted"}, start={"picture": "yard.png"})
    doc["cast"]["bird"].update(unseen=True, picture="bird.png")
    Image.new("RGB", (32, 32)).save("bird.png")
    loaded, shots, _ = compiled(doc)
    keys = orders(loaded, shots)
    start = keys["open.start"]
    assert start["identities"] == keys["open.end"]["identities"]
    assert list(start["identities"]) == ["robot"]
    assert start["identities"]["robot"]["picture"].endswith("robot-painted.png")
    assert "identities" not in keys["set.wide"]
    monkeypatch.setattr(
        board.semantic,
        "ask",
        lambda *a, **kw: [dict(answer=True, reason="wrong species")],
    )
    args = (Painter(), {"a": start}, (32, 32), 1, 3, tmp_path / "k", tmp_path)
    _, rows = board.storyboard(*args, dict(check_identity=True))
    assert rows[0]["ok"] is None and rows[0]["unavailable"]
    _, rows = board.storyboard(*args, dict(check_identity=True, vision_model="local"))
    assert rows[0]["failed"] == (1, 0) and rows[0]["ok"] is False


def test_identity_interrupted_retry(doc, tmp_path, monkeypatch):
    def ask(images, questions, **kw):
        if len(images) == 1:
            return [dict(answer=True, reason="visible")]
        if "take-1" in str(images[1]):
            raise ConnectionError("offline")
        return [dict(answer=True, reason="wrong species")]

    monkeypatch.setattr(board.semantic, "ask", ask)
    order = dict(
        refs=[],
        base=None,
        prompt="x",
        check=[{"ask": "?", "is": True}],
        identities={"actor": dict(picture="robot.png")},
    )
    args = (Painter(), {"a": order}, (32, 32), 1, 3, tmp_path / "k", tmp_path)
    _, rows = board.storyboard(*args, dict(check_identity=True, vision_model="local"))
    assert rows[0]["take"] == 0 and rows[0]["failed"] == (1, 0)
    assert "offline" in rows[0]["unavailable"] and rows[0]["ok"] is None
    assert len(args[0].jobs) == 2


def test_identity_calibration(doc, tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    from identity_calibration import calibrate

    loaded, shots, _ = compiled(doc)
    keys = orders(loaded, shots)
    write("old/scenario.json", scenario(loaded, shots, frames(keys)))
    write(
        "old/storyboard.json", [dict(id="open.start", path=str(tmp_path / "yard.png"))]
    )
    Image.new("RGB", (32, 32), "blue").save("bird.png")
    write(
        "new/storyboard.json",
        [
            dict(
                id="b.end",
                path=str(tmp_path / "bird.png"),
                identities={"bird": dict(picture=str(tmp_path / "bird.png"))},
            )
        ],
    )

    def ask(images, questions, **kw):
        portrait, frame = map(Path, images)
        return [dict(answer=portrait.name == "bird.png", reason="test")]

    monkeypatch.setattr(board.semantic, "ask", ask)
    counts = calibrate(tmp_path, dict(vision_model="local"))
    assert counts["right"] == counts["swapped"] == 2
    assert counts["hits"] == counts["false_alarms"] == 1
    offline = calibrate(tmp_path, {})
    assert offline["unavailable"] == 4 and offline["hit_rate"] is None
    # Both characters are now present. A byte-identical copy under another
    # name must not become a negative control either.
    both = dict(robot=dict(picture="../robot.png"), bird=dict(picture="../bird.png"))
    write(
        "new/storyboard.json", [dict(id="b.end", path="../yard.png", identities=both)]
    )
    counts = calibrate(tmp_path, dict(vision_model="local"))
    assert counts["right"] == 3 and counts["swapped"] == 1
    both["bird"]["picture"] = "../robot-painted.png"
    write(
        "new/storyboard.json", [dict(id="b.end", path="../yard.png", identities=both)]
    )
    assert calibrate(tmp_path, dict(vision_model="local"))["swapped"] == 0


QUAD = [[0.1, 0.1], [0.8, 0.2], [0.7, 0.8], [0.1, 0.9]]


@pytest.mark.parametrize(
    "change",
    [
        dict(at=[[0, 0], [1.1, 0], [1, 1], [0, 1]]),
        dict(at=[QUAD[i] for i in (0, 2, 1, 3)]),
        dict(at=[[0, 0], [0.001, 0], [0.001, 0.001], [0, 0.001]]),
        dict(font="missing.ttf"),
        dict(picture="yard.png"),
        dict(cut_white=True),
        dict(wear=1.1),
        dict(opacity=-1),
        dict(colour="red"),
    ],
)
def test_bad_overlay(doc, change):
    doc["setups"]["wide"]["overlays"] = [dict({"text": "A", "at": QUAD}, **change)]
    with pytest.raises(ValueError, match="overlay|Missing files"):
        compiled(doc)


def test_overlay_library_paths(doc, tmp_path):
    folder = tmp_path / "library"
    folder.mkdir()
    (folder / "face.ttf").write_bytes(font_path({}).read_bytes())
    layers = [dict(text="Я", font="face.ttf", at=QUAD), dict(picture="a.png", at=QUAD)]
    doc["setups"]["wide"]["overlays"] = layers
    write(folder / "shared.json", dict(setups=doc.pop("setups")))
    doc["library"] = "library/shared.json"
    with pytest.raises(ValueError, match="Missing files"):
        compiled(doc)
    Image.new("RGB", (32, 32)).save(folder / "a.png")
    loaded, _, _ = compiled(doc)
    text, picture = loaded["setups"]["wide"]["overlays"]
    assert Path(text["font"]) == folder / "face.ttf"
    assert Path(picture["picture"]) == folder / "a.png"


def test_cut_white_keeps_enclosed_white_and_alpha(tmp_path):
    pixels = np.full((24, 24, 4), 255, np.uint8)
    pixels[4:20, 4:20] = (20, 30, 40, 110)
    pixels[8:16, 8:16] = 255
    pixels[6, 6, 3] = 0
    path = tmp_path / "mark.png"
    Image.fromarray(pixels).save(path)
    result = np.asarray(artwork(dict(picture=path, cut_white=True)))
    assert not result[0, :, 3].any()
    assert np.array_equal(result[4:20, 4:20], pixels[4:20, 4:20])


def test_overlay_cache_and_background(doc, tmp_path, monkeypatch):
    painter = Painter()
    setup = doc["setups"]["wide"]
    restored = []

    def record(base, edit, target):
        restored.append(base)
        with Image.open(base) as image:
            image.save(target)

    monkeypatch.setattr(board, "restore", record)

    def render():
        loaded, shots, _ = compiled(doc)
        keys = orders(loaded, shots)
        paths, rows = board.storyboard(
            painter, keys, (32, 32), 1, 1, tmp_path / "k", tmp_path, {}
        )
        job = scenario(loaded, shots, paths)
        assert job["assets"][job["scenes"][-1]["background"]] == paths["set.wide"]
        assert read("storyboard.json")[0]["path"] == paths["set.wide"]
        return rows[0], paths

    raw, _ = render()
    setup["overlays"] = [dict(picture="mark.png", at=QUAD)]
    Image.new("RGB", (24, 24), "red").save("mark.png")
    first, paths = render()
    assert first["empty"] == raw["path"] != first["path"]
    assert restored[-2] == painter.jobs[-2]["image_refs"][0] == first["path"]
    assert render()[1] == paths
    Image.new("RGB", (24, 24), "blue").save("mark.png")
    second, changed = render()
    assert second["empty"] == first["empty"]
    assert all(changed[key] != paths[key] for key in paths)
    assert len(painter.jobs) == 7  # One set and three pairs of edits.


def test_supplied_set_and_crop(doc, tmp_path):
    for shot in doc["shots"]:
        shot["setup"] = "close"
    Image.new("RGB", (32, 32), "red").save("red.png")
    Image.new("RGB", (32, 32), "blue").save("blue.png")
    doc["setups"]["wide"].update(
        picture="yard.png", overlays=[dict(picture="red.png", at=QUAD)]
    )
    crop = dict(of="wide", left=0.2, top=0.2, width=0.4)
    doc["setups"]["close"].update(
        crop=crop, overlays=[dict(picture="blue.png", at=QUAD)]
    )
    loaded, shots, _ = compiled(doc)
    sets = {k: v for k, v in orders(loaded, shots).items() if k.startswith("set.")}
    paths, rows = board.storyboard(None, sets, (160, 160), 1, 1, tmp_path, tmp_path, {})
    assert rows[1]["empty"] == str(
        board.fit(rows[0]["empty"], (160, 160), tmp_path / "supplied", crop)
    )
    close = read_image(paths["set.close"])
    assert close[80, 80, 0] > 140 and close[80, 150, 2] > 140
    wide = read_image(paths["set.wide"])
    assert (wide[22, 110] == 128).all() and wide[22, 30, 2] > 140


def test_surface_texture_shadow_and_layer_order(tmp_path):
    wall = np.full((120, 160, 3), 150, np.uint8)
    wall[::2] = 170
    source = tmp_path / "wall.png"
    Image.fromarray(wall).save(source)
    at = [[0.25, 0.25], [0.75, 0.25], [0.75, 0.75], [0.25, 0.75]]
    for colour in ("red", "blue"):
        Image.new("RGB", (40, 40), colour).save(tmp_path / (colour + ".png"))
    red = dict(picture=tmp_path / "red.png", at=at)
    blue = dict(picture=tmp_path / "blue.png", at=at, surface="paint", wear=0)
    paint = read_image(composite(source, [red, blue], tmp_path))
    sign = read_image(composite(source, [blue, red], tmp_path))
    assert paint[60, 80, 0] > 200 and sign[60, 80, 2] > 200
    assert paint[50:70, 80, 0].std() > 5
    assert sign[50:70, 80, 2].std() < 1
    assert sign[92, 80].max() < wall[92, 80].min()


def test_paint_light_and_repeatability(tmp_path):
    item = dict(text="СЕВЕР\nЮГ", colour="#ffffff", at=QUAD)
    for level in (32, 180):
        path = tmp_path / f"{level}.png"
        Image.new("RGB", (320, 180), (level,) * 3).save(path)
        result = read_image(composite(path, [item], tmp_path))
        again = read_image(composite(path, [item], tmp_path / "again"))
        assert np.array_equal(result, again)
        assert result[:85].max() > level + 20 and result[100:].max() > level + 20
        assert result.max() < 100 if level == 32 else result.max() > 220
        clean = read_image(composite(path, [dict(item, wear=0)], tmp_path))
        assert np.count_nonzero(clean != result) > 100
        off = read_image(composite(path, [dict(item, opacity=0)], tmp_path))
        assert (off == level).all()


def test_restore_keeps_untouched_pixels(tmp_path):
    rng = np.random.default_rng(1)
    base = rng.integers(60, 120, (180, 320, 3), np.uint8)
    edited = np.clip(base * 1.3 + 9, 0, 255).astype(np.uint8)
    edited[60:120, 200:260] = (0, 0, 255)
    write_image(tmp_path / "base.png", base)
    write_image(tmp_path / "edited.png", edited)
    target = tmp_path / "out.png"
    assert 0 < restore(tmp_path / "base.png", tmp_path / "edited.png", target) < 0.4
    result = read_image(target)
    assert (result[:, :150] == base[:, :150]).all()
    assert result[90, 230, 2] > 180 and result[90, 230, 1] < 60


def test_restore_ignores_a_sharpened_texture(tmp_path):
    wave = np.sin(np.arange(320) / 5)

    def stripes(depth):
        return np.tile((120 + depth * wave)[None, :, None], (180, 1, 3))

    edited = stripes(60)
    edited[70:120, 200:250] = (0, 0, 255)
    write_image(tmp_path / "base.png", stripes(25).astype(np.uint8))
    write_image(tmp_path / "edited.png", edited.astype(np.uint8))
    target = tmp_path / "out.png"
    assert 0 < restore(tmp_path / "base.png", tmp_path / "edited.png", target) < 0.2
    result = read_image(target)
    assert (result[:, :150] == read_image(tmp_path / "base.png")[:, :150]).all()
    assert result[95, 225, 2] > 180


def test_restore_keeps_limbs_that_blend_with_the_ground(tmp_path):
    base = np.full((180, 320, 3), 60, np.uint8)
    edited = base.copy()
    edited[40:100, 140:180] = (20, 40, 200)
    edited[100:135, 150:158] = 78
    write_image(tmp_path / "base.png", base)
    write_image(tmp_path / "edited.png", edited)
    restore(tmp_path / "base.png", tmp_path / "edited.png", tmp_path / "out.png")
    result = read_image(tmp_path / "out.png")
    assert result[125, 154].min() > 72
    assert (result[:, :90] == 60).all()


def test_restore_leaves_no_sharper_rim_around_a_figure(tmp_path):
    wave = np.sin(np.arange(320) / 5)

    def stripes(depth):
        return np.tile((120 + depth * wave)[None, :, None], (180, 1, 3))

    base = stripes(25)
    edited = stripes(60)
    # A figure in the middle, and far from it a floor whose texture got stronger.
    edited[50:120, 150:190] = (0, 0, 255)
    edited[150:172, 20:60] = base[150:172, 20:60] * 2.2 - 110
    write_image(tmp_path / "base.png", base.astype(np.uint8))
    write_image(tmp_path / "edited.png", edited.clip(0, 255).astype(np.uint8))
    restore(tmp_path / "base.png", tmp_path / "edited.png", tmp_path / "out.png")
    result = read_image(tmp_path / "out.png").astype(float)
    assert result[85, 170, 2] > 180
    assert np.abs(result - base)[50:120, 100:138].max() < 12
    assert np.abs(result - base)[145:].max() < 12


def test_restore_keeps_dark_legs_on_a_dark_floor(tmp_path):
    rng = np.random.default_rng(5)
    base = cv2.GaussianBlur(
        rng.normal(30, 60, (360, 640)).astype(np.float32), (0, 0), 6
    )
    base = np.repeat(np.clip(base, 0, 255)[..., None], 3, axis=2).astype(np.uint8)
    edited = base.copy()
    edited[80:200, 280:360] = (60, 160, 200)
    edited[200:300, 290:320] = edited[200:300, 325:350] = 24
    write_image(tmp_path / "base.png", base)
    write_image(tmp_path / "edit.png", edited)
    restore(tmp_path / "base.png", tmp_path / "edit.png", tmp_path / "out.png")
    result = read_image(tmp_path / "out.png").astype(int)
    legs = np.abs(result[215:270, 300:312] - edited[215:270, 300:312].astype(int))
    assert legs.mean() < 5


def test_restore_accepts_a_much_bolder_texture(tmp_path):
    rng = np.random.default_rng(6)
    wall = cv2.GaussianBlur(rng.normal(0, 90, (360, 640)).astype(np.float32), (0, 0), 2)
    base = np.repeat((130 + wall)[..., None], 3, axis=2)
    edited = np.clip(130 + (base - 130) * 4.5, 0, 255).astype(np.uint8)
    edited[120:240, 280:360] = (40, 40, 220)
    write_image(tmp_path / "base.png", base.astype(np.uint8))
    write_image(tmp_path / "edit.png", edited)
    share = restore(tmp_path / "base.png", tmp_path / "edit.png", tmp_path / "out.png")
    assert share and share < 0.3


def test_restore_does_not_patch_a_set_drawn_anew(tmp_path):
    rng = np.random.default_rng(2)
    for name in ("base", "edited"):
        noise = cv2.resize(rng.integers(0, 255, (18, 32, 3), np.uint8), (320, 180))
        write_image(tmp_path / (name + ".png"), noise)
    target = tmp_path / "out.png"
    assert restore(tmp_path / "base.png", tmp_path / "edited.png", target) is None


def test_a_close_camera_is_cut_from_the_set(doc, tmp_path):
    wide = np.zeros((360, 640, 3), np.uint8)
    wide[90:180, 160:320] = 255
    write_image(tmp_path / "wide.png", wide)
    crop = dict(left=0.25, top=0.25, width=0.25)
    path = board.fit(tmp_path / "wide.png", (320, 180), tmp_path / "s", crop)
    assert read_image(path).shape == (180, 320, 3)
    assert read_image(path)[5:-5, 5:-5].min() > 250
    doc["setups"]["close"]["crop"] = dict(crop, of="wide")
    for shot in doc["shots"]:
        shot["setup"] = "close"
    loaded, shots, _ = compiled(doc)
    keys = orders(loaded, shots)
    assert list(keys).index("set.wide") < list(keys).index("set.close")
    assert keys["set.close"]["base"] == "set.wide"
    doc["setups"]["close"]["crop"] = dict(crop, left=0.9, of="close")
    with pytest.raises(ValueError, match="leaves the picture.*not a crop itself"):
        compiled(doc)


def test_restore_keeps_a_new_light_and_drops_specks(tmp_path):
    base = np.full((180, 320, 3), 90, np.uint8)
    edited = base.copy()
    edited[60:110, 60:110] = (20, 90, 200)
    edited[140:146, 250:256] = 200
    write_image(tmp_path / "base.png", base)
    write_image(tmp_path / "edited.png", edited)
    restore(tmp_path / "base.png", tmp_path / "edited.png", tmp_path / "out.png")
    result = read_image(tmp_path / "out.png")
    assert result[85, 85, 2] > 180
    assert (result[130:, 230:] == 90).all()


def test_empty_places_stay_empty(doc):
    loaded, shots, _ = compiled(doc)
    keys = orders(loaded, shots)
    assert keys["set.wide"]["check"][0]["is"] == 0
    doc["shots"] = [dict(doc["shots"][1], cast=[], start={"show": "an empty yard"})]
    doc["shots"][0]["beats"] = [{"do": "the box opens"}]
    loaded, shots, _ = compiled(doc)
    v4 = scenario(loaded, shots, frames(orders(loaded, shots)))
    assert any("Nobody enters" in c for c in v4["scenes"][0]["constraints"])


def prompts(doc):
    loaded, shots, _ = compiled(doc)
    write("job.json", scenario(loaded, shots, frames(orders(loaded, shots))))
    return [u["request"]["settings"]["prompt"] for u in plan("job.json")["units"]]


def test_camera_holds_the_keyframe_unless_a_beat_moves_it(doc):
    still = prompts(doc)
    assert all("tripod" in text for text in still)
    # The keyframe has its own framing, naming another one makes the camera move.
    assert not any("locked" in text for text in still)
    doc["shots"][0]["beats"][0]["camera"] = "slow push towards the gate"
    moving = prompts(doc)[0]
    assert "tripod" not in moving
    assert "slow push towards the gate" in moving


def test_missing_checker_is_not_a_pass(tmp_path, monkeypatch):
    order = {
        "a": dict(refs=[], base=None, prompt="x", check=[{"ask": "?", "is": True}])
    }
    painter = Painter()
    _, rows = board.storyboard(
        painter, order, (32, 32), 1, 3, tmp_path / "k", tmp_path, {}
    )
    assert rows[0]["ok"] is None and "vision_model" in rows[0]["unavailable"]
    assert len(painter.jobs) == 1


def test_character_without_a_picture_is_cast_once(doc):
    robot = doc["cast"]["robot"]
    del robot["picture"], robot["looks"]["painted"]["picture"]
    doc["shots"][1]["wear"] = {"robot": "painted"}
    doc["cast"]["bird"]["unseen"] = True
    loaded, shots, _ = compiled(doc)
    jobs = portraits(loaded, shots)
    assert list(jobs) == ["robot", "robot.painted"]
    assert jobs["robot.painted"]["base"] == "robot"
    ready = cast_pictures(loaded, frames(jobs))
    assert portraits(ready, shots) == {}
    keys = orders(ready, shots)
    assert keys["open.start"]["refs"][0] == "robot.png"
    v4 = scenario(ready, shots, frames(keys))
    assert v4["assets"]["cast-robot_painted-0"] == "robot.painted.png"


def test_unseen_voice_stays_out_of_the_picture(doc):
    doc["cast"]["bird"]["unseen"] = True
    loaded, shots, _ = compiled(doc)
    keys = orders(loaded, shots)
    assert not any("paper bird" in k["prompt"] for k in keys.values())
    doc["shots"][0]["cast"] = ["robot", "bird"]
    doc["shots"][0]["beats"].append({"do": "x", "say": {"who": "bird", "text": "Hey"}})
    with pytest.raises(ValueError, match="visible character"):
        compiled(doc)


def test_speech_is_levelled_without_music(tmp_path, monkeypatch):
    black = ["-f", "lavfi", "-i", "color=size=64x64:duration=1"]
    media.ff(tmp_path / "film.mp4", *black, "-f", "lavfi", "-i", "sine=duration=1")
    monkeypatch.setattr(produce, "execute", lambda job: dict(final=read(job)))
    job = produce.score(dict(title="x", seed=1), tmp_path / "film.mp4", tmp_path)
    check(job)
    finish = job["scenes"][0]["finish"]
    assert finish["mix"]["lufs"] == produce.LOUDNESS and "music" not in finish


def test_sheet_has_no_empty_columns(tmp_path):
    Image.new("RGBA", (100, 50)).save(tmp_path / "a.png")
    row = dict(label="кадр", path=tmp_path / "a.png", ok=None)
    with Image.open(sheet([row] * 2, tmp_path / "s.jpg", width=100)) as image:
        assert image.size == (206, 76)


def test_voice_follows_every_look(doc):
    doc["shots"][0]["wear"] = {"robot": "painted"}
    doc["shots"][1]["beats"][0]["say"] = {"who": "robot", "text": "Empty again"}
    loaded, shots, _ = compiled(doc)
    media.ff(Path("robot.wav").resolve(), "-f", "lavfi", "-i", "sine=duration=3")
    keys = frames(orders(loaded, shots))
    v4 = scenario(loaded, shots, keys, {"robot": "robot.wav"})
    assert v4["characters"]["robot"]["voice_reference"] == "robot.wav"
    assert v4["characters"]["robot_painted"]["voice_reference"] == "robot.wav"
    write("job.json", v4)
    settings = [u["request"]["settings"] for u in plan("job.json")["units"]]
    assert settings[0]["audio_guide"] == settings[1]["audio_guide"]
    assert not settings[2].get("audio_guide")


def test_one_recording_per_speaker(doc, tmp_path, monkeypatch):
    made = []

    def design(folder, entry, language, seed):
        made.append(entry["voice"])
        path = folder / "voice.wav"
        path.write_bytes(b"voice")
        return path

    monkeypatch.setattr(casting, "design", design)
    monkeypatch.setattr(casting, "verify_workers", lambda *a: None)
    loaded, _, _ = compiled(doc)
    config = {"installed": [casting.DESIGNER]}
    first = casting.voices(loaded, tmp_path / "v", config)
    assert list(first) == ["robot"]
    assert casting.voices(loaded, tmp_path / "v", config) == first and len(made) == 1
    loaded["cast"]["robot"]["voice_sample"] = "own.wav"
    assert casting.voices(loaded, tmp_path / "v", config) == {"robot": "own.wav"}


def test_shipped_example():
    loaded = load(ROOT / "examples/direction.json")
    shots, notes = review(loaded)
    assert not notes and [s["id"] for s in shots] == ["pour", "line"]


def test_step_beats_are_local_to_the_native_mix(doc):
    for beat in doc["shots"][0]["beats"]:
        beat["steps"] = True
    loaded, shots, _ = compiled(doc)
    job = scenario(loaded, shots, frames(orders(loaded, shots)))
    actions = job["scenes"][0]["actions"]
    assert all(a["steps"] for a in actions)
    write("job.json", job)
    first, second, _ = plan("job.json")["units"]
    split = actions[0]["duration_seconds"]
    assert first["steps"] == [
        dict(id="b1", start=0, end=split, dialogue=False),
        dict(id="b2", start=split, end=first["duration_seconds"], dialogue=True),
    ]
    assert "steps" not in second
    for action in actions:
        del action["steps"]
    write("job.json", job)
    assert plan("job.json")["units"][0]["request"] == first["request"]


@pytest.mark.parametrize("own_picture", [True, False])
def test_look_takes_only_clothing_from_a_picture(doc, own_picture):
    robot = doc["cast"]["robot"]
    robot["looks"] = {"coat": {"look": "a red coat", "clothing": "coat.png"}}
    frames(["coat"])
    if not own_picture:
        del robot["picture"]
    for shot in doc["shots"]:
        shot.pop("wear", None)
    doc["shots"][1]["wear"] = {"robot": "coat"}
    loaded, shots, _ = compiled(doc)
    job = portraits(loaded, shots)["robot.coat"]
    assert Path(job["refs"][-1]) == Path("coat.png").resolve()
    # The portrait always comes first: it is either given or drawn before.
    assert len(job["refs"]) == 1 + own_picture and bool(job["base"]) != own_picture
    assert "clothing from Reference 2" in job["prompt"]
    robot["looks"]["coat"]["picture"] = "coat.png"
    with pytest.raises(ValueError):
        compiled(doc)


def test_start_draws_only_who_is_there(doc):
    first = doc["shots"][0]
    first["start"]["show"] = "robot stands alone beside the box"
    loaded, shots, notes = compiled(doc)
    everybody = orders(loaded, shots)["open.start"]
    assert "bird:" in everybody["prompt"] and any("Set start.cast" in n for n in notes)
    first["start"]["cast"] = ["robot"]
    loaded, shots, notes = compiled(doc)
    keys = orders(loaded, shots)
    alone = keys["open.start"]
    assert "robot:" in alone["prompt"] and "bird:" not in alone["prompt"]
    assert "bird" not in alone["identities"]
    assert "bird:" in keys["open.end"]["prompt"]
    assert not any("Set start.cast" in n for n in notes)
    first["start"]["cast"] = ["stranger"]
    with pytest.raises(ValueError, match="stranger is not in the shot"):
        compiled(doc)


def test_frame_nouns_do_not_change_the_edit(doc):
    first = doc["shots"][0]
    first["start"]["cast"] = ["robot"]
    first["end"]["cast"] = ["bird"]
    loaded, shots, _ = compiled(doc)
    before = orders(loaded, shots)
    assert before["open.start"]["phrases"] == [
        "tin robot",
        "person",
        "animal",
        "box",
    ]
    doc["cast"]["robot"]["noun"] = "robot"
    doc["cast"]["bird"]["noun"] = "paper bird"
    doc["props"]["box"]["noun"] = "crate"
    loaded, shots, _ = compiled(doc)
    after = orders(loaded, shots)
    assert after["open.start"]["phrases"] == ["robot", "crate"]
    assert after["open.end"]["phrases"] == ["paper bird", "crate"]
    assert before["open.start"]["prompt"] == after["open.start"]["prompt"]


def test_mask_cache_is_below_the_raw_edit(tmp_path, monkeypatch):
    painter = Painter()
    base = tmp_path / "base.png"
    Image.new("RGB", (32, 32), "gray").save(base)
    order = dict(base="set", refs=[base], check=[], prompt="edit", phrases=["person"])
    args = (painter, order, (32, 32), 1, 1, tmp_path)
    calls = []

    def worker(folder, name, cfg, source, output, **options):
        calls.append((name, options["phrases"]))
        assert options["executable"] == "segment_worker.py"
        if name == "cuda":
            raise RuntimeError("full")
        path = folder / "mask.png"
        write(output, [dict(mask=str(path))])
        Image.new("L", (32, 32)).save(path)

    monkeypatch.setattr(board.segment.hybrid, "worker", worker)
    monkeypatch.setattr(board.segment.speech, "choose_device", lambda *_: ("cuda", ""))
    plain = board.draw(*args, {})
    assert not calls and "mask" not in plain
    config = dict(segment_model=base, python="worker")
    first = board.draw(*args, config)
    assert "fallback" in first and first["path"] != plain["path"]
    assert board.draw(*args, config) == first
    assert calls == [("cuda", ["person"]), ("cpu", ["person"])]
    mask = np.zeros((32, 32), np.uint8)
    mask[10:20, 10:20] = 255
    write_image(first["mask"], mask)
    second = board.draw(*args, config)
    assert "fallback" not in second and first["path"] != second["path"]
    monkeypatch.setattr(board, "RESTORE_VERSION", 999)
    third = board.draw(*args, config)
    assert third["path"] != second["path"] and len(calls) == 2
    order["phrases"] = ["robot"]
    assert board.draw(*args, config)["path"] != third["path"]
    assert calls[-1] == ("cpu", ["robot"]) and len(painter.jobs) == 1


def test_species_names_the_character_without_clothes():
    from video_factory.director.props import species

    assert (
        species("one tall blue robot with a red scarf, two arms") == "tall blue robot"
    )
    assert species("old wooden puppet, green hat") == "old wooden puppet"


def test_end_frame_may_start_from_its_own_empty_set(doc):
    doc["shots"][0]["end"]["from"] = "set.wide"
    loaded, shots, _ = compiled(doc)
    assert orders(loaded, shots)["open.end"]["base"] == "set.wide"
    doc["shots"][0]["end"]["from"] = "set.close"
    with pytest.raises(ValueError, match="names no earlier keyframe"):
        compiled(doc)


def test_unknown_language_borrows_a_foreign_sample(doc, tmp_path, monkeypatch):
    spoken = []

    def design(folder, entry, language, seed):
        spoken.append(language)
        path = folder / "voice.wav"
        path.write_bytes(b"voice")
        return path

    monkeypatch.setattr(casting, "design", design)
    monkeypatch.setattr(casting, "verify_workers", lambda *a: None)
    doc["language"] = "Finnish"
    loaded, _, _ = compiled(doc)
    config = {"installed": [casting.DESIGNER]}
    assert list(casting.voices(loaded, tmp_path / "v", config)) == ["robot"]
    assert spoken == ["english"]


def test_relight_repaints_a_finished_set(doc):
    name, setup = next(iter(doc["setups"].items()))
    night = {k: v for k, v in setup.items() if k not in ("picture", "crop")}
    doc["setups"]["night"] = dict(night, light="blue moonlight", relight=name)
    first = doc["shots"][0]
    doc["shots"].append(
        dict(
            {k: first[k] for k in ("cast", "beats") if k in first},
            id="later",
            setup="night",
            start={"show": "the same view at night"},
        )
    )
    for beat in doc["shots"][-1]["beats"]:
        beat.pop("change", None)
    loaded, shots, _ = compiled(doc)
    keys = orders(loaded, shots)
    assert keys["set.night"]["base"] == "set." + name and keys["set.night"]["whole"]
    assert list(keys).index("set." + name) < list(keys).index("set.night")
    doc["setups"]["night"]["relight"] = "nowhere"
    with pytest.raises(ValueError, match="relight needs a drawn setup"):
        compiled(doc)


def test_sets_never_depend_on_themselves(doc):
    first, second = list(doc["setups"])[:2]
    layer = {"text": "SIGN", "at": [[0.1, 0.1], [0.4, 0.1], [0.4, 0.4], [0.1, 0.4]]}
    doc["setups"][first]["overlays"] = [layer]
    doc["setups"]["night"] = dict(
        place="yard", camera="wide", light="moonlight", relight=first
    )
    area = dict(left=0.1, top=0.1, width=0.5)
    doc["setups"]["detail"] = dict(
        place="yard", camera="close", crop=dict(area, of="night")
    )
    loaded, _, _ = compiled(doc)
    assert decorated(loaded, "detail") and not decorated(loaded, second)
    del doc["setups"][first]["overlays"]
    doc["setups"][first]["crop"] = dict(area, of="night")
    with pytest.raises(ValueError, match="made from itself"):
        compiled(doc)


def test_a_take_never_goes_on_from_an_outdated_prop(doc):
    first = doc["shots"][0]
    first.pop("end", None)
    act = [{"do": "Robot waits"}]
    base = dict(cast=["robot"], props=["box"], beats=act)
    doc["shots"] = [
        first,
        dict(
            base,
            id="later",
            setup="close",
            start={"show": "robot near the box", "state": {"box": "crushed"}},
        ),
        dict(base, id="back", setup="wide"),
    ]
    with pytest.raises(ValueError, match="box changed off screen since open"):
        compiled(doc)
    doc["shots"][2]["start"] = {"show": "robot near the crushed box", "cut": True}
    assert compiled(doc)[1][2]["before"] == {"box": "crushed"}


def test_new_light_keeps_the_detail_of_the_set(tmp_path):
    noise = np.random.default_rng(1)
    fine = noise.integers(60, 200, (45, 80, 1)).repeat(3, axis=2).astype(np.uint8)
    day = cv2.resize(fine, (640, 360), interpolation=cv2.INTER_CUBIC)
    harsh = noise.normal(0, 12, day.shape)
    night = np.clip(day * [0.7, 0.45, 0.3] + harsh, 0, 255).astype(np.uint8)
    other = np.rot90(day, 2)
    for name, picture in (("day", day), ("night", night), ("other", other)):
        cv2.imwrite(str(tmp_path / f"{name}.png"), picture)
    result = {}
    for name in ("night", "other"):
        relit(tmp_path / "day.png", tmp_path / f"{name}.png", tmp_path / "out.png")
        result[name] = cv2.imread(str(tmp_path / "out.png"))
    clean = day * [0.7, 0.45, 0.3]
    assert np.abs(result["night"] - clean).mean() < np.abs(night - clean).mean() / 2
    # Another view shares no detail with the set and is left alone.
    assert (result["other"] == other).all()


def test_every_take_is_searched_for_surplus_characters(doc):
    doc["cast"]["bird"]["unseen"] = True
    doc["shots"][1]["check_cast"] = False
    loaded, shots, _ = compiled(doc)
    first, second, _ = scenario(loaded, shots, frames(orders(loaded, shots)))["scenes"]
    # A voice from off screen is nobody to be seen.
    assert [c["is"] for c in first["checks"][-2:]] == [1, False]
    assert not any("up_to" in c for c in second.get("checks", []))


def test_silent_characters_are_watched_during_a_line(doc):
    loaded, shots, _ = compiled(doc)
    scene = scenario(loaded, shots, frames(orders(loaded, shots)))["scenes"][0]
    spans = [c for c in scene["checks"] if isinstance(c.get("at"), list)]
    say = next(b["say"] for b in doc["shots"][0]["beats"] if "say" in b)
    assert say["who"] == "robot"
    assert ["paper bird" in c["ask"] for c in spans] == [True]
    assert 0 <= spans[0]["at"][0] < spans[0]["at"][1] <= scene["duration_seconds"]


def test_take_without_portraits_keeps_the_descriptions(doc):
    loaded, shots, _ = compiled(doc)
    write("job.json", scenario(loaded, shots, frames(orders(loaded, shots))))
    unit = plan("job.json")["units"][0]
    request = without_pictures(unit["request"])
    settings = request["settings"]
    assert unit["request"]["settings"]["image_refs"] and not settings["image_refs"]
    assert "character - " not in settings["prompt"]
    assert "robot, tin robot" in settings["prompt"]
    # The first and the last frame are still bound.
    assert "<Picture 1>" in settings["prompt"] and "<Picture 2>" in settings["prompt"]
    check_resolved(request, settings)


def test_portraits_stay_for_a_character_who_comes_later(doc):
    def shown():
        loaded, shots, _ = compiled(doc)
        keys = frames(orders(loaded, shots))
        return [
            s.get("opening_shows_cast", False)
            for s in scenario(loaded, shots, keys)["scenes"]
        ]

    assert shown()[0]
    doc["shots"][0]["start"]["cast"] = ["robot"]
    assert not shown()[0]
