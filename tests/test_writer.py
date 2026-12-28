import base64
import copy
import io
import json

import pytest
from PIL import Image

from video_factory import writer
from video_factory.planner import plan
from video_factory.storage import read

PLOT = "Робот берёт цветок. Робот говорит: «Это тебе»."


def beat(what, line="", seconds=4):
    speaker = "hero" if line else ""
    return dict(what=what, actors=["hero"], speaker=speaker, line=line, seconds=seconds)


STORY = {
    "title": "Flower",
    "language": "Russian",
    "visual_style": "Photorealistic",
    "characters": [
        dict(id="hero", name="Робот", appearance="Toy robot", picture="image_1.png")
    ],
    "places": [
        dict(id="room", description="Room", lighting="Dim", picture="image_2.png")
    ],
    "props": [dict(id="flower", description="Red", start="on the table", picture="")],
    "scenes": [
        dict(
            place="room",
            cast=[],
            props=["flower"],
            beats=[beat("Берёт цветок"), beat("Говорит тепло", "Это тебе")],
        )
    ],
}


def shot(count, change=None):
    actions = [
        dict(action="The hero moves.", emotion="calm", changes=[]) for _ in range(count)
    ]
    if change:
        actions[0]["changes"] = [dict(prop="flower", to=change)]
    return dict(
        opening_composition="The hero stands",
        camera="Locked wide shot",
        actions=actions,
        ending_composition="The hero stands still",
    )


def verdict(missing=None):
    facts = [dict(fact="робот", where="1", shown=True, fix="")]
    if missing:
        facts.append(dict(fact="цветок", where="", shown=False, fix=missing))
    return {"facts": facts}


def changed(value, change):
    value = copy.deepcopy(value)
    change(value)
    return value


class Server:
    """Answer by requested schema: queued replies first, then valid defaults."""

    def __init__(self):
        self.calls = []
        self.stories = []
        self.plots = []
        self.shots = []
        self.reviews = []

    def __call__(self, endpoint, route, body=None, timeout=600):
        self.calls.append((route, copy.deepcopy(body)))
        if route == "/api/show":
            return {"capabilities": ["vision"]}
        if route != "/api/chat":
            return {}
        schema = body["format"]
        if schema == writer.VERDICT:
            reply = self.reviews.pop(0) if self.reviews else verdict()
        elif schema == writer.PLOT:
            reply = self.plots.pop(0)
        elif schema == writer.STORY:
            reply = self.stories.pop(0) if self.stories else STORY
        else:
            count = schema["properties"]["actions"]["minItems"]
            reply = self.shots.pop(0) if self.shots else shot(count)
        text = reply if isinstance(reply, str) else json.dumps(reply)
        return {"message": {"content": text}, "done_reason": "stop"}

    def asked(self, kind):
        """Last message of every request for a story or for shots."""
        return [
            body["messages"][-1]["content"]
            for route, body in self.calls
            if route == "/api/chat"
            and body["format"] != writer.VERDICT
            and (body["format"] == writer.STORY) == (kind == "story")
        ]


@pytest.fixture
def server(monkeypatch):
    server = Server()
    monkeypatch.setattr(writer, "call", server)
    return server


@pytest.fixture
def argv(tmp_path):
    (tmp_path / "pics").mkdir()
    for name in ("робот 1", "room"):
        Image.new("RGB", (64, 64)).save(tmp_path / "pics" / f"{name}.png")
    return [
        PLOT,
        f"--character=Робот={tmp_path / 'pics' / 'робот 1.png'}",
        f"--background={tmp_path / 'pics' / 'room.png'}",
        f"--out={tmp_path / 'out' / 'video.json'}",
        "--model=test",
    ]


def test_builds_a_valid_scenario(server, argv, tmp_path):
    server.shots.append(shot(2, "in the hero's hand"))
    assert writer.main(argv + ["--format=16:9", "--seed=7"]) == 0
    path = tmp_path / "out" / "video.json"
    doc = read(path)
    assert doc["assets"] == {
        "character_hero": "../pics/робот 1.png",
        "environment_room": "../pics/room.png",
    }
    assert doc["generation"] == {
        "width": 1024,
        "height": 576,
        "aspect_ratio": "16:9",
        "seed": 7,
    }
    scene = doc["scenes"][0]
    assert scene["cast"] == ["hero"]
    assert [r["role"] for r in scene["references"]] == ["character", "environment"]
    assert scene["actions"][0]["transitions"] == {
        "flower": {"from": "on the table", "to": "in the hero's hand"}
    }
    assert scene["dialogue"][0]["text"] == "Это тебе"
    assert len(plan(path)["units"]) == 1
    first = server.calls[1][1]["messages"][1]
    assert len(first["images"]) == 2
    assert "image_1.png — персонаж: Робот" in first["content"]
    assert server.calls[-1] == ("/api/generate", {"model": "test", "keep_alive": 0})
    names = sorted(p.name for p in path.parent.iterdir())
    assert names == ["video.json", "video.story.txt"]


@pytest.mark.parametrize(
    "bad, reason",
    [
        ("no json here", "нет JSON"),
        ({"title": "x"}, "схеме"),
        (
            changed(STORY, lambda s: s["characters"][0].update(picture="image_2.png")),
            "не подходит",
        ),
        (changed(STORY, lambda s: s["places"][0].update(picture="")), "ровно один раз"),
        (changed(STORY, lambda s: s["scenes"][0].update(cast=["ghost"])), "ghost"),
        (
            changed(
                STORY, lambda s: s["scenes"][0]["beats"][1].update(line="Держи подарок")
            ),
            "Пропущена или изменена реплика «Это тебе»",
        ),
        (
            changed(
                STORY, lambda s: s["scenes"][0]["beats"].append(beat("Говорит", "Ура"))
            ),
            "нет в замысле",
        ),
        (
            changed(STORY, lambda s: s["places"][0].update(lighting="Темно")),
            "на английском",
        ),
    ],
)
def test_returns_story_problems_to_the_model(server, argv, bad, reason):
    server.stories.append(bad)
    assert writer.main(argv) == 0
    first, second = server.asked("story")
    assert reason in second


@pytest.mark.parametrize(
    "bad, reason",
    [
        (shot(1), "ровно 2"),
        (shot(2, "в лапе"), "на английском"),
        (changed(shot(2), lambda s: s.update(camera=" ")), "пусто"),
        (
            changed(
                shot(2, "x"), lambda s: s["actions"][0]["changes"][0].update(prop="q")
            ),
            "неизвестный предмет",
        ),
        (
            changed(shot(2), lambda s: s["actions"][1].update(action="Says Это тебе")),
            "слова реплики",
        ),
    ],
)
def test_fixes_one_scene_without_rewriting_the_story(server, argv, bad, reason):
    server.shots.append(bad)
    assert writer.main(argv) == 0
    assert len(server.asked("story")) == 1
    assert reason in server.asked("shots")[1]


@pytest.mark.parametrize("duration", [5, 16])
def test_duration_is_strict_even_on_last_attempt(server, argv, tmp_path, duration):
    assert writer.main(argv + [f"--duration={duration}", "--attempts=2"]) == 1
    assert len(server.asked("story")) == 2
    assert not (tmp_path / "out" / "video.json").exists()


def test_fits_a_long_video(server, argv, tmp_path):
    long = changed(
        STORY,
        lambda s: s["scenes"][0].update(
            beats=[beat("Берёт цветок") for _ in range(20)]
            + [beat("Тепло", "Это тебе")]
        ),
    )
    server.stories.extend([STORY, long])
    assert writer.main(argv + ["--duration=100"]) == 0
    assert "короче ролика" in server.asked("story")[1]
    doc = read(tmp_path / "out" / "video.json")
    lengths = [s["duration_seconds"] for s in doc["scenes"]]
    assert sum(lengths) == doc["duration_seconds"] == 100
    assert all(10 <= n <= 20 for n in lengths)


def test_carries_props_between_scenes(server, argv, tmp_path):
    two = changed(STORY, lambda s: s["scenes"].append(copy.deepcopy(s["scenes"][0])))
    two["scenes"][0]["beats"].pop()
    server.stories.append(two)
    server.shots.extend([shot(1, "in the paw"), shot(2)])
    assert writer.main(argv) == 0
    doc = read(tmp_path / "out" / "video.json")
    assert doc["scenes"][1]["props"] == {"flower": "in the paw"}
    assert "- flower: in the paw" in server.asked("shots")[1]


def test_review_returns_missing_facts(server, argv, tmp_path):
    server.reviews.append(verdict("цветок не показан"))
    server.stories.extend([STORY, changed(STORY, lambda s: s.update(title="Better"))])
    assert writer.main(argv) == 0
    assert "цветок не показан" in server.asked("story")[1]
    assert read(tmp_path / "out" / "video.json")["title"] == "Better"


def test_review_keeps_the_last_valid_story(server, argv, tmp_path):
    server.reviews.append(verdict("цветок"))
    server.stories.extend([STORY, "nothing"])
    assert writer.main(argv + ["--attempts=2"]) == 0
    assert read(tmp_path / "out" / "video.json")["title"] == "Flower"


def test_gives_up_without_writing(server, argv, tmp_path):
    server.stories.extend(["nothing", "nothing"])
    assert writer.main(argv + ["--attempts=2"]) == 1
    assert not list((tmp_path / "out").iterdir())


def test_never_overwrites_user_files(server, argv, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    plot = out / "video.story.txt"
    plot.write_text(PLOT, encoding="utf8")
    assert writer.main(argv) == 1
    assert writer.main([f"--story-file={plot}", "--force", *argv[1:]]) == 1
    assert plot.read_text(encoding="utf8") == PLOT and not server.calls


@pytest.mark.parametrize(
    "plot, extra",
    [("Он говорит: «...»", []), (PLOT + " Он: «" + "а " * 40 + "»", ["--duration=10"])],
)
def test_rejects_an_unusable_plot_before_the_model(server, argv, plot, extra):
    assert writer.main([plot, *argv[1:], *extra]) == 1
    assert not server.calls


def test_works_without_pictures(server, tmp_path):
    plain = copy.deepcopy(STORY)
    plain["characters"][0]["picture"] = plain["places"][0]["picture"] = ""
    server.stories.append(plain)
    out = tmp_path / "video.json"
    assert writer.main([PLOT, f"--out={out}", "--model=test"]) == 0
    assert "assets" not in read(out)


def test_transparent_pictures_get_a_neutral_backdrop(tmp_path):
    path = tmp_path / "cutout.png"
    Image.new("RGBA", (32, 32), (0, 0, 0, 0)).save(path)
    shown = Image.open(io.BytesIO(base64.b64decode(writer.encode(path))))
    assert min(shown.getpixel((16, 16))) > 180


def test_stretches_beats_to_close_a_small_gap():
    story = copy.deepcopy(STORY)
    assert writer.set_times(story, 13) == 0
    assert sum(b["seconds"] for b in story["scenes"][0]["beats"]) == 13
    assert writer.set_times(story, 30) == 18


def test_silent_beats_forbid_invented_speech(server, argv, tmp_path):
    silent = dict(STORY["scenes"][0], beats=[beat("Машет")])
    server.stories.append(changed(STORY, lambda s: s["scenes"].append(silent)))
    assert writer.main(argv + ["--mute-silent"]) == 0
    talking, quiet = read(tmp_path / "out" / "video.json")["scenes"]
    first, second = (a["action"] for a in talking["actions"])
    assert "Nobody speaks" in first and "Nobody speaks" not in second
    assert "finish" not in talking and "speech" not in talking["negative_instructions"]
    assert quiet["finish"]["mix"]["native"] == 0
    assert "speech" in quiet["negative_instructions"]
    assert writer.hush(["a", "b"], "a") == " b silent with closed lips."


def test_continues_an_unchanged_scene_from_its_last_frame(server, argv, tmp_path):
    def extend(story):
        story["places"].append(
            dict(id="yard", description="Yard", lighting="Sun", picture="")
        )
        first = story["scenes"][0]
        story["scenes"] += [
            dict(first, beats=[beat("Машет", seconds=5)] * 4),
            dict(first, place="yard", beats=[beat("Идёт")]),
        ]

    server.stories.append(changed(STORY, extend))
    server.shots.extend(
        [
            changed(shot(2), lambda s: s.update(ending_composition="Hero at the left")),
            changed(shot(4), lambda s: s.update(camera="Close-up")),
            changed(shot(1), lambda s: s.update(camera="Low angle")),
        ]
    )
    assert writer.main(argv) == 0
    path = tmp_path / "out" / "video.json"
    first, second, third = read(path)["scenes"]
    assert "previous_frame" not in first and "previous_frame" not in third
    assert second["previous_frame"] is True and second["duration_seconds"] == 20
    assert second["opening_composition"] == "Hero at the left"
    assert second["camera"] == first["camera"] and third["camera"] == "Low angle"
    assert plan(path)["units"][1]["previous_frame"] is True
    requests = server.asked("shots")
    assert "без склейки" in requests[1] and "без склейки" not in requests[2]


@pytest.mark.parametrize("key, value", [("cast", ["hero", "fox"]), ("props", ["cup"])])
def test_new_people_or_props_need_a_new_frame(key, value):
    scene = dict(STORY["scenes"][0], cast=["hero"])
    assert writer.continues({"scenes": [scene, scene]}, 1)
    assert not writer.continues({"scenes": [scene, dict(scene, **{key: value})]}, 1)


def event(what, line="", speaker="Робот"):
    return dict(what=what, speaker=speaker if line else "", line=line)


def draft_plot(*events):
    return dict(
        title="Цветок",
        style="Мягкий свет",
        characters=[dict(name="Робот", look="Серый")],
        scenes=[dict(place="Комната", events=list(events))],
    )


def rewrite(argv, tmp_path, *extra):
    out = tmp_path / "plot.txt"
    code = writer.main([*argv, "--rewrite", f"--out={out}", *extra])
    return code, out


def test_rewrites_a_draft_into_a_usable_plot(server, argv, tmp_path, capsys):
    server.plots.append(
        draft_plot(event("Робот берёт «цветок»"), event("Он улыбается", "«Это тебе»"))
    )
    code, out = rewrite(argv, tmp_path)
    assert code == 0
    text = out.read_text(encoding="utf8")
    assert "- Робот\n" in text  # The picture defines the look.
    assert "- Он улыбается. Робот говорит: «Это тебе»" in text
    assert writer.quotes(text) == ["Это тебе"]
    assert json.loads(capsys.readouterr().out)["plot"] == text
    assert not list(tmp_path.glob("*.json"))
    assert server.calls[-1][1] == {"model": "test", "keep_alive": 0}


@pytest.mark.parametrize(
    "bad, reason, extra",
    [
        (draft_plot(event("Говорит", "Держи")), "Нет дословно", []),
        (draft_plot(event("Говорит", "Это тебе", "Лиса")), "нет героя Лиса", []),
        (draft_plot(event("Говорит", "Это тебе")), "Добавь около", ["--duration=20"]),
        (
            draft_plot(*[event("Машет")] * 9, event("Говорит", "Это тебе")),
            "Сократи",
            ["--duration=20"],
        ),
        (
            dict(
                draft_plot(event("", "Это тебе")), characters=[dict(name="A", look="")]
            ),
            "Нет героев с картинками",
            [],
        ),
    ],
)
def test_returns_draft_problems_to_the_model(
    server, argv, tmp_path, bad, reason, extra
):
    good = draft_plot(*[event("Машет")] * 3, event("Говорит", "Это тебе"))
    server.plots.extend([bad, good])
    code, out = rewrite(argv, tmp_path, *extra)
    assert code == 0 and out.exists()
    asked = [b["messages"][-1]["content"] for r, b in server.calls if r == "/api/chat"]
    assert reason in asked[1]
