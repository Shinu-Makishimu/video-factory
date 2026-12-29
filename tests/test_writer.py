"""Offline model replies, real direction validation and compilation."""

import json
import re
from copy import deepcopy
from pathlib import Path

import pytest
from PIL import Image

from video_factory import writer
from video_factory.configuration import check
from video_factory.director import lint, orders, scenario
from video_factory.director.document import FPS, LONGEST, seconds
from video_factory.director.produce import direct
from video_factory.storage import read
from video_factory.writer_shots import dressed
from video_factory.writer_story import PASSAGE, SHIFT, cut, cyrillic

SOURCE = "Речь: «Начали!»"


def beat(**values):
    return dict(
        dict(
            what="Поворот",
            actors=["actor"],
            speaker="",
            line="",
            seconds=5,
            enters=[],
            leaves=[],
            changes=[],
        ),
        **values,
    )


def person(key):
    return dict(
        id=key,
        name=key,
        noun="person",
        look="adult in grey",
        voice="low and calm",
        unseen=False,
        outfits=[],
        picture="",
    )


def scene(*beats):
    return dict(
        place="room",
        time_passed=False,
        light="",
        meanwhile=[],
        present=["actor"],
        wear=[],
        props=["item"],
        beats=list(beats),
    )


@pytest.fixture
def story():
    return dict(
        title="Проба",
        language="Russian",
        style="natural light",
        sound="room tone",
        characters=[person("actor")],
        places=[
            dict(id="room", look="white studio", light="soft daylight", picture="")
        ],
        props=[
            dict(id="item", look="white box", noun="box", starts="closed", picture="")
        ],
        scenes=[scene(beat(speaker="actor", line="Начали!"), beat())],
    )


def answer(count=2, **values):
    return dict(
        dict(
            setup="wide",
            camera="fixed wide shot",
            framed=["actor"],
            props=["item"],
            start="The actor faces left.",
            end="The actor faces right.",
            actions=[
                dict(do="The actor turns.", tone="calm", steps=False)
                for _ in range(count)
            ],
            checks=[],
        ),
        **values,
    )


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    def invoke(replies, *args, source=SOURCE, code=0, review=False):
        queue = iter(replies)
        messages = []
        unloaded = []

        def request(endpoint, route, body, timeout=None):
            if route == "/api/generate":
                unloaded.append(body["keep_alive"])
                return {}
            if route == "/api/show":
                return {"capabilities": ["vision"]}
            assert route == "/api/chat"
            assert 0 <= body["options"]["seed"] <= writer.MAX_SEED
            messages.append(body["messages"])
            reply = next(queue)
            return dict(message=dict(content=json.dumps(reply, ensure_ascii=False)))

        monkeypatch.setattr(writer, "call", request)
        argv = [source, "--model=test", "--out=film.json", *args]
        if not review:
            argv.append("--no-review")
        assert writer.main(argv) == code
        assert list(queue) == []
        assert unloaded == ([0] if messages else [])
        return messages

    return invoke


def compiled(path):
    doc, shots, keys, _ = lint(path)
    assert orders(doc, shots) == keys
    result = scenario(doc, shots, {key: key + ".png" for key in keys})
    check(result)
    return result


def test_direction(run, story, capsys):
    Image.new("RGBA", (8, 8)).save("actor.png")
    story["characters"][0].update(
        picture="image_1.png", outfits=[dict(id="other", look="blue shirt")]
    )
    story["scenes"][0]["wear"] = [dict(who="actor", outfit="other")]
    proposal = answer(
        checks=[
            {"ask": "Is the item closed?", "is": True, "at": "end"},
            {"ask": "How many walls are visible?", "is": 1, "at": "start"},
        ]
    )
    for action in proposal["actions"]:
        action["steps"] = True
    messages = run(
        [story, proposal],
        "--character=actor=actor.png",
        "--duration=7",
        "--format=16:9",
        f"--seed={writer.MAX_SEED}",
        "--out=sub/film.json",
    )
    assert messages[0][1]["images"]
    report = json.loads(capsys.readouterr().out)
    assert set(report) == {"written", "title", "shots", "duration_seconds", "story"}
    assert "Начали!" in Path(report["story"]).read_text(encoding="utf8")
    path = Path(report["written"])
    doc = read(path)
    assert doc["cast"]["actor"]["picture"] == "../actor.png"
    assert doc["direction"] == 1 and "version" not in doc and "avoid" not in doc
    assert doc["seed"] == writer.MAX_SEED and doc["format"] == "16:9"
    assert doc["setups"]["wide"]["light"] == "soft daylight"
    assert doc["dialogue"] == "sound_first"
    assert report["shots"] == 1
    assert report["duration_seconds"] == direct(path, until="lint")["seconds"] > 7
    shot = doc["shots"][0]
    assert "end" not in shot and "cut" not in shot["start"]
    assert shot["wear"] == {"actor": "other"}
    assert sum(b["seconds"] for b in shot["beats"]) == 7
    assert shot["beats"][0]["seconds"] == seconds({"say": {"text": "Начали!"}})
    assert shot["beats"][1]["steps"]
    assert "steps" not in shot["beats"][0]
    assert [c.get("weight") for c in shot["check"]] == [None, None, "prefer"]
    assert len(lint(path)[1][0]["checks"]) == 4
    result = compiled(path)
    assert result["scenes"][0]["dialogue"][0]["speaker"] == "actor_other"


def test_presence_and_states(run, story):
    story["characters"] += [person("other"), dict(person("off"), unseen=True)]
    story["scenes"] = [
        scene(
            beat(enters=["other"], changes=[dict(prop="item", to="open")]),
            beat(leaves=["other"], changes=[dict(prop="item", to="empty")]),
        ),
        scene(
            beat(
                speaker="off", line="Начали!", changes=[dict(prop="item", to="closed")]
            )
        ),
    ]
    pair = answer(1, framed=["actor", "other"])
    requests = run([story, pair, pair, answer(1)])
    doc, shots, _, _ = lint("film.json")
    a, b, c = doc["shots"]
    assert a["start"]["cast"] == ["actor"] and a["end"]["cast"] == ["actor", "other"]
    assert [q["is"] for q in a["check"]] == [1, 2]
    assert "start" not in b and b["end"]["cast"] == ["actor"]
    assert shots[1]["start"] == {"use": a["id"] + ".end"}
    assert c["start"]["cut"] and c["cast"] == ["actor", "off"]
    assert c["start"]["cast"] == c["end"]["cast"] == ["actor"]
    assert [s["before"]["item"] for s in shots] == ["closed", "open", "empty"]
    context = json.loads(requests[-1][1]["content"])
    assert context["present"] == ["actor"] and context["props"] == {"item": "empty"}
    assert context["cameras"]["wide"]["last"] == context["previous"]["last"]
    assert compiled("film.json")["scenes"][-1]["dialogue"][0]["speaker"] == "off"


def test_return_to_camera(run, story):
    story["scenes"] = [
        scene(
            beat(seconds=7),
            beat(seconds=7),
            beat(seconds=7, changes=[dict(prop="item", to="open")]),
            beat(seconds=7),
        )
    ]
    a = answer(1)
    b = answer(1, setup="side")
    run([story, a, a, b, a], source="Без слов")
    doc, shots, _, _ = lint("film.json")
    assert "dialogue" not in doc
    assert shots[1]["continued"] == shots[0]["id"]
    assert "cut" not in doc["shots"][2]["start"]
    assert doc["shots"][3]["start"]["cut"]
    assert len(compiled("film.json")["scenes"]) == 4


def test_adjacent_camera_rejects_jump(run, story):
    story["characters"].append(person("other"))
    story["scenes"] = [scene(beat(seconds=7), beat(seconds=7, actors=["other"]))]
    story["scenes"][0]["present"].append("other")
    messages = run(
        [
            story,
            answer(1),
            answer(1, framed=["other"]),
            answer(1, setup="side", framed=["other"]),
        ],
        source="Поворот",
    )
    assert "другую камеру" in messages[-1][-1]["content"]
    assert len(messages) == 4


def test_resume_earlier_camera_after_an_insert(run, story):
    story["scenes"] = [scene(beat(seconds=7), beat(seconds=7), beat(seconds=7))]
    messages = run(
        [story, answer(1), answer(1, setup="side"), answer(1, start="")],
        source="Поворот",
    )
    context = json.loads(messages[-1][1]["content"])
    assert set(context["cameras"]) == {"wide", "side"}
    assert context["previous"]["setup"] == "side"
    _, shots, _, _ = lint("film.json")
    assert shots[-1]["continued"] == shots[0]["id"]


def test_long_line_requires_split_before_provider_rounding(run, story):
    line = " ".join(["слово"] * 32)
    bad = deepcopy(story)
    bad["scenes"] = [scene(beat(speaker="actor", line=line))]
    half = " ".join(line.split()[:16])
    story["scenes"] = [
        scene(beat(speaker="actor", line=half), beat(speaker="actor", line=half))
    ]
    messages = run([bad, story, answer(1), answer(1)], source=f"Речь: «{line}»")
    assert "раздели" in messages[1][-1]["content"]
    shots = lint("film.json")[1]
    assert all(s["frames"] <= LONGEST * FPS for s in shots)
    assert " ".join(s["beats"][0]["say"]["text"] for s in shots) == line


@pytest.mark.parametrize(
    "edit,reason",
    [
        (lambda s: s.update(style="серый"), "style"),
        (lambda s: s.update(sound="soft music"), "sound"),
        (lambda s: s["characters"][0].update(voice=""), "voice"),
        (lambda s: s["characters"][0].update(look="deep voice"), "look"),
        (lambda s: s["characters"][0].update(id="!"), "id"),
        (lambda s: s["characters"][0].update(picture="fake"), "картинка"),
        (
            lambda s: s["scenes"][0].update(wear=[dict(who="actor", outfit="unknown")]),
            "wear",
        ),
        (lambda s: s["scenes"][0].update(present=[]), "отсутствуют"),
        (
            lambda s: s["scenes"][0]["beats"][1].update(enters=["actor"]),
            "повторный вход",
        ),
        (lambda s: s["scenes"][0]["beats"][0].update(leaves=["actor"]), "отсутствуют"),
        (lambda s: s["scenes"][0]["beats"][0].update(line="Начали."), "дословные"),
        (
            lambda s: s["scenes"][0]["beats"][1].update(line="Ещё", speaker="actor"),
            "дословные",
        ),
        (lambda s: s["scenes"][0]["beats"][0].update(line="", speaker=""), "дословные"),
        (lambda s: s["scenes"].append(dict(scene(beat()), present=[])), "time_passed"),
        (
            lambda s: s["scenes"][0]["beats"][0].update(
                changes=[dict(prop="extra", to="open")]
            ),
            "props",
        ),
        (
            lambda s: s["scenes"][0]["beats"][0].update(
                changes=[dict(prop="item", to="открыт")]
            ),
            "английском",
        ),
    ],
)
def test_story_retry(run, story, edit, reason):
    bad = deepcopy(story)
    edit(bad)
    calls = run([bad, story, answer()])
    assert [len(c) for c in calls] == [2, 4, 2]
    assert reason in calls[1][-1]["content"]


def test_reports_multiple_problems(run, story):
    bad = deepcopy(story)
    bad["scenes"][0]["beats"][0].update(changes=[dict(prop="item", to="open")])
    bad["scenes"].append(scene(beat(changes=[dict(prop="item", to="open")])))
    bad["characters"][0]["voice"] = ""
    bad["scenes"][0]["beats"][0]["line"] = "Далее."
    calls = run([bad, story, answer()])
    assert all(
        word in calls[1][-1]["content"] for word in ("voice", "уже", "дословные")
    )


@pytest.mark.parametrize(
    "edit,reason",
    [
        (lambda a: a.update(framed=[]), "framed"),
        (lambda a: a.update(start=""), "show"),
        (lambda a: a.update(camera="сбоку"), "camera"),
        (lambda a: a.update(setup="bad key"), "$.setups"),
        (lambda a: a["actions"][0].update(do="Начали!"), "английском"),
        (lambda a: a["actions"].pop(), "actions"),
        (
            lambda a: a.update(checks=[{"ask": "Visible?", "is": True, "at": 100}]),
            "outside the shot",
        ),
        (
            lambda a: a.update(checks=[{"ask": "Visible?", "is": "yes", "at": "end"}]),
            "is",
        ),
        (
            lambda a: a.update(
                checks=[{"ask": "Visible?", "is": True, "at": "end"}] * 3
            ),
            "checks",
        ),
    ],
)
def test_shot_retry(run, story, edit, reason):
    bad = answer()
    edit(bad)
    calls = run([story, bad, answer()])
    assert [len(c) for c in calls] == [2, 2, 4]
    assert calls[-1][:2] == calls[1]
    assert reason in calls[-1][-1]["content"]


def test_english_line_order(run, story):
    story["language"] = "English"
    story["scenes"][0]["beats"] = [
        beat(line=text, speaker="actor") for text in ("One.", "Two.")
    ]
    bad = deepcopy(story)
    bad["scenes"][0]["beats"].reverse()
    proposal = answer()
    proposal["actions"][1]["do"] = "The actor says One."
    calls = run([bad, story, proposal, answer()], source='Speech: "One." — “Two.”')
    assert "дословные" in calls[1][-1]["content"]
    assert "actions" in calls[3][-1]["content"]
    assert [d["text"] for d in compiled("film.json")["scenes"][0]["dialogue"]] == [
        "One.",
        "Two.",
    ]


def test_uncertain_counts(run, story):
    story["places"][0]["look"] = "A studio with people in the background"
    run([story, answer()])
    shot = read("film.json")["shots"][0]
    assert "check" not in shot
    assert [c["ask"] for c in shot["start"]["check"]] == ["Is the white box closed?"]


def test_partial_entry(run, story):
    story["characters"].append(person("other"))
    story["scenes"][0]["beats"][1]["enters"] = ["other"]
    run([story, answer(framed=["actor", "other"], end="A figure is halfway inside.")])
    shot = read("film.json")["shots"][0]
    assert [c["at"] for c in shot["check"]] == ["start"]
    assert [c["ask"] for c in shot["end"]["check"]] == ["Is the white box closed?"]


def test_unseen_voice_needs_a_visible_listener(run, story):
    story["characters"].append(dict(person("off"), unseen=True))
    story["scenes"] = [scene(beat(speaker="off", line="Начали!", actors=[]))]
    bad = deepcopy(story)
    bad["scenes"][0]["present"] = []
    bad["characters"].pop(0)
    messages = run([bad, story, answer(1, framed=[]), answer(1)])
    assert "unseen" in messages[1][-1]["content"]
    assert "visible character" in messages[3][-1]["content"]
    assert compiled("film.json")["scenes"][0]["dialogue"][0]["speaker"] == "off"


def test_two_voices_one_visible_actor(run, story):
    story["characters"].append(dict(person("off"), unseen=True))
    story["scenes"] = [
        scene(beat(speaker="off", line="Раз."), beat(speaker="actor", line="Два."))
    ]
    run([story, answer(1), answer(1)], source="Речь: «Раз.» — «Два.»")
    assert len(compiled("film.json")["scenes"]) == 2


def test_picture_used_once(run, story):
    Image.new("RGB", (8, 8)).save("one.png")
    story["characters"][0]["picture"] = "image_1.png"
    story["characters"].append(person("other"))
    story["scenes"][0]["present"].append("other")
    bad = deepcopy(story)
    bad["characters"][1]["picture"] = "image_1.png"
    calls = run([bad, story, answer()], "--character=one.png", "--no-vision")
    assert "ровно один раз" in calls[1][-1]["content"]
    assert "images" not in calls[0][1]


def test_forced_write_failure_restores_outline(run, story, monkeypatch):
    target = Path("film.json").resolve()
    outline = target.with_suffix(".story.txt")
    outline.write_bytes(b"original")
    replace = Path.replace

    def fail(self, destination):
        if destination == target:
            raise OSError("cannot publish")
        return replace(self, destination)

    monkeypatch.setattr(Path, "replace", fail)
    run([story, answer()], "--force", code=1)
    assert list(Path.cwd().iterdir()) == [outline]
    assert outline.read_bytes() == b"original"


def test_cut_preserves_events():
    beats = [
        beat(seconds=6),
        beat(seconds=6),
        beat(seconds=2, line="Yes", speaker="actor"),
    ]
    assert list(cut(beats)) == [beats[:1], beats[1:]]
    beats *= 6
    chunks = list(cut(beats))
    assert [b for chunk in chunks for b in chunk] == beats
    assert all(sum(b["seconds"] for b in chunk) <= LONGEST for chunk in chunks)


def test_fatal_lint_writes_nothing(run, story):
    story["scenes"].append(scene(beat(changes=[dict(prop="item", to="open")])))
    bad = answer(1, end="")
    calls = run([story, answer(), bad, bad], "--attempts=2", code=1)
    assert "show" in calls[-1][-1]["content"]
    assert not list(Path.cwd().iterdir())


def test_seed_and_duration(run, story, monkeypatch):
    run([], f"--seed={writer.MAX_SEED + 1}", code=1)
    run([story, story], "--duration=100", "--attempts=2", code=1)
    assert not list(Path.cwd().iterdir())
    monkeypatch.setattr(writer.random, "randint", lambda low, high: high)
    run([story, answer()])
    assert read("film.json")["seed"] == writer.MAX_SEED
    run([], code=1)


def test_review(run, story):
    missing = dict(
        facts=[dict(fact="Поворот", where="", shown=False, fix="Верни поворот")]
    )
    messages = run([story, missing, story, dict(facts=[]), answer()], review=True)
    assert "Верни поворот" in messages[2][-1]["content"]


def test_rewrite(run, capsys):
    plot = dict(
        title="Проба",
        style="Студия",
        characters=[dict(name="Роль", look="Серый костюм")],
        scenes=[
            dict(
                place="Зал",
                events=[dict(what="Поворот", speaker="Роль", line="Начали!")],
            )
        ],
    )
    bad = deepcopy(plot)
    bad["scenes"][0]["events"][0]["line"] = "Иначе"
    run([bad, plot], "--rewrite", "--out=plot.txt")
    report = json.loads(capsys.readouterr().out)
    assert writer.quotes(report["plot"]) == ["Начали!"]
    assert Path("plot.txt").read_text(encoding="utf8") == report["plot"]


def test_chat_example(tmp_path):
    prompt = (Path(__file__).parents[1] / "docs/llm-scenario-prompt.md").read_text(
        encoding="utf8"
    )
    (example,) = re.findall(r"\x60{3}json\n(.*?)\n\x60{3}", prompt, re.S)
    path = tmp_path / "example.json"
    path.write_text(example, encoding="utf8")
    assert direct(path, until="lint")["shots"]
    assert compiled(path)["scenes"]


def test_a_prop_outside_the_picture_is_not_checked(run, story):
    story["scenes"] = [
        scene(beat(seconds=7), beat(seconds=7, changes=[dict(prop="item", to="open")]))
    ]
    hidden = answer(1, setup="side", props=[])
    messages = run(
        [story, answer(1, props=["ghost"]), hidden, hidden], source="Поворот"
    )
    assert "ghost" in messages[2][-1]["content"]
    first, second = lint("film.json")[1]
    assert first["shot"]["props"] == [] and len(first["checks"]) == 2
    # A change is always part of the shot, whatever the model says.
    assert second["shot"]["props"] == ["item"]
    assert "Is the white box open?" in [c["ask"] for c in second["checks"]]


def test_accented_latin_is_english_enough(run, story):
    story["places"][0]["look"] = "small café"
    run([story, answer()])
    assert lint("film.json")[0]["places"]["room"]["look"] == "small café"


def test_another_time_of_day_changes_the_light(run, story):
    later = dict(scene(beat()), time_passed=True, light="blue night light")
    story["scenes"] = [scene(beat()), later]
    messages = run([story, answer(1), answer(1)], source="Поворот")
    first, second = lint("film.json")[0]["shots"]
    assert first["setup"] == "wide" and second["setup"] == "wide_2"
    doc, _, keys, _ = lint("film.json")
    assert doc["setups"]["wide_2"] == dict(
        doc["setups"]["wide"], light="blue night light", relight="wide"
    )
    assert keys["set.wide_2"]["base"] == "set.wide" and "start" in second
    assert json.loads(messages[-1][1]["content"])["light"] == "blue night light"


@pytest.mark.parametrize(
    "spoil, reason",
    [
        (lambda s: s["scenes"][0]["beats"][0].update(what="Проходит ночь"), "новую"),
        (lambda s: s["scenes"][0]["beats"][0].update(what="He turns"), "по-русски"),
        (lambda s: s["places"][0].update(light="day, then night"), "постоянный"),
        (
            lambda s: s["scenes"][0].update(light="daylight turning to dusk"),
            "постоянный",
        ),
    ],
)
def test_time_never_passes_inside_a_scene(run, story, spoil, reason):
    bad = deepcopy(story)
    spoil(bad)
    messages = run([bad, story, answer()])
    assert reason in messages[1][-1]["content"]


def test_a_listed_newcomer_still_enters(run, story):
    story["characters"].append(person("other"))
    story["scenes"][0]["present"].append("other")
    story["scenes"][0]["beats"][1]["enters"] = ["other"]
    run([story, answer(framed=["actor", "other"])])
    shot = lint("film.json")[0]["shots"][0]
    assert shot["start"]["cast"] == ["actor"]
    assert shot["end"]["cast"] == ["actor", "other"]


def test_a_prop_changes_while_time_passes(run, story):
    later = dict(
        scene(beat()),
        time_passed=True,
        light="grey morning light",
        meanwhile=[dict(prop="item", to="open")],
    )
    bad = dict(later, time_passed=False)
    wrong = dict(story, scenes=[scene(beat()), bad])
    story["scenes"] = [scene(beat()), later]
    messages = run([wrong, story, answer(1), answer(1, props=[])], source="Поворот")
    assert "meanwhile" in messages[1][-1]["content"]
    assert json.loads(messages[-1][1]["content"])["props"] == {"item": "open"}
    shots = lint("film.json")[1]
    assert shots[1]["shot"]["start"]["state"] == {"item": "open"}
    assert "change" not in shots[1]["beats"][0] and shots[1]["shot"]["props"] == []


def test_another_time_needs_its_own_light(run, story):
    later = dict(scene(beat()), time_passed=True)
    bad = dict(story, scenes=[scene(beat()), later])
    good = dict(story, scenes=[scene(beat()), dict(later, light="grey morning light")])
    messages = run([bad, good, answer(1), answer(1)], source="Поворот")
    assert "опиши в light" in messages[1][-1]["content"]


def test_a_change_off_screen_can_be_undone_on_screen(run, story):
    story["scenes"] = [
        scene(beat()),
        dict(
            scene(beat(changes=[dict(prop="item", to="closed")])),
            time_passed=True,
            light="grey morning light",
            meanwhile=[dict(prop="item", to="open")],
        ),
        dict(scene(beat()), time_passed=True, light="soft daylight"),
    ]
    run([story, answer(1), answer(1), answer(1, setup="wide_2")], source="Поворот")
    doc, shots, _, _ = lint("film.json")
    assert [s["before"]["item"] for s in shots] == ["closed", "open", "closed"]
    assert compiled("film.json")["scenes"][1]["props"] == {"item": "open"}
    # The first light is back, so the first set is used again.
    assert [s["setup"] for s in shots] == ["wide", "wide_2", "wide"]
    assert doc["shots"][2]["start"]["cut"]


def test_ordinary_words_are_not_the_passage_of_time():
    assert not SHIFT.search("steady white light in a changing room")
    assert not PASSAGE.search("The guard on duty that day passes the key")
    assert PASSAGE.search("Она уходит. Проходит ночь.")
    assert SHIFT.search("daylight changing from morning to night")
    assert not cyrillic("A woman says: «Привет!»") and cyrillic("Она: «Hi»")


def test_pictures_are_asked_about_props(run, story):
    story["props"][0]["starts"] = "covered with dust"
    story["scenes"] = [scene(beat(changes=[dict(prop="item", to="clean and shiny")]))]
    asked = [{"ask": "Is the wall white?", "is": True, "at": "all"}]
    run([story, answer(1, checks=asked)], source="Поворот")
    shot = lint("film.json")[0]["shots"][0]
    start, end = ([c["ask"] for c in shot[k]["check"]] for k in ("start", "end"))
    assert start[1:] == ["Is the white box covered with dust?", "Is the wall white?"]
    assert end[1:] == ["Is the white box clean and shiny?", "Is the wall white?"]
    assert "Is the white box clean and shiny?" in [c["ask"] for c in shot["check"]]
    assert all(c["weight"] == "prefer" for c in shot["start"]["check"][1:])


@pytest.mark.parametrize("setup, weight", [("wide", "must"), ("side", "prefer")])
def test_a_continued_take_must_end_with_the_right_props(run, story, setup, weight):
    opened = beat(seconds=7, changes=[dict(prop="item", to="open")])
    story["scenes"] = [scene(opened, beat(seconds=7))]
    run([story, answer(1), answer(1, setup=setup)], source="Поворот")
    first, second = lint("film.json")[1]
    assert ("start" in second["shot"]) == (setup == "side")
    (asked,) = [c for c in first["checks"] if c["ask"] == "Is the white box open?"]
    assert asked["weight"] == weight


def test_a_changing_prop_is_described_without_its_state(run, story):
    story["scenes"] = [scene(beat(changes=[dict(prop="item", to="open")]))]
    bad = deepcopy(story)
    bad["props"][0]["look"] = "closed white box"
    bad["places"][0]["look"] = "A studio with a box on a table"
    messages = run([bad, story, answer(1)], source="Поворот")
    assert "props.item.look" in messages[1][-1]["content"]
    assert "убери «box»" in messages[1][-1]["content"]


def test_fixtures_and_steady_props_may_stay_in_the_set(run, story):
    story["props"][0].update(noun="door", look="white door", starts="closed")
    story["places"][0]["look"] = "A studio with a white door"
    story["scenes"] = [scene(beat(changes=[dict(prop="item", to="open")]))]
    assert len(run([story, answer(1)], source="Поворот")) == 2


def test_an_outfit_says_who_wears_it():
    assert dressed("robot", "yellow raincoat") == "robot wearing yellow raincoat"
    assert dressed("robot", "Robot in a coat") == "Robot in a coat"
