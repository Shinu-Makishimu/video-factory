import io
import json
from unittest.mock import Mock

import pytest
from PIL import Image

from video_factory import generation
from video_factory.planner import plan
from video_factory.postprocessing import Cache
from video_factory.postprocessing.media import ff
from video_factory.qa import continuity, semantic
from video_factory.storage import environment, read, write

QUESTION = {"ask": "Is a cube visible?", "is": True}


@pytest.fixture
def job(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("VIDEO_FACTORY_CONFIG", raising=False)
    write("factory.local.json", dict(vision_model="local", runs="work"))
    Image.new("RGB", (160, 96)).save("still.png")
    scene = dict(
        id="first",
        duration_seconds=1,
        starting_frame=dict(strategy="provided", asset="still"),
        actions=[dict(id="move", duration_seconds="remaining", action="Roll a cube")],
        generation=dict(seed=7),
    )
    return dict(
        version=4,
        title="Test",
        assets={"still": "still.png"},
        generation=dict(width=160, height=96, native_audio=False),
        duration_seconds=1,
        scenes=[scene],
    )


@pytest.mark.parametrize(
    "checks",
    [
        [],
        [{}],
        [dict(QUESTION, ask=" ")],
        [dict(QUESTION, extra=1)],
        [dict(QUESTION, weight="maybe")],
        *[[dict(QUESTION, at=x)] for x in [-1, 1, True, "middle"]],
        *[[dict(QUESTION, **{"is": x})] for x in [-1, 100, 0.5, "yes"]],
    ],
)
def test_invalid(job, checks):
    job["scenes"][0]["checks"] = checks
    write("job.json", job)
    with pytest.raises(ValueError):
        plan("job.json")


def test_plan(job):
    write("job.json", job)
    old = plan("job.json")
    assert "checks" not in old["units"][0]
    job["scenes"][0]["checks"] = [QUESTION]
    write("job.json", job)
    new = plan("job.json")
    assert new["units"][0].pop("checks") == [QUESTION]
    assert json.dumps(old["units"]) == json.dumps(new["units"])
    job["scenes"][0]["finish"] = dict(source="clip.mp4")
    write("job.json", job)
    with pytest.raises(ValueError, match="source"):
        plan("job.json")


def test_speech_plan(job):
    write("job.json", job)
    old = plan("job.json")["units"][0]
    scene = job["scenes"][0]
    scene["speech_check"] = "script"
    write("job.json", job)
    new = plan("job.json")["units"][0]
    assert new["speech_check"] == "script" and new["dialogue"] == []
    assert "speech_check" not in old and old["request"] == new["request"]
    for value in (True, "other", {"python": "worker"}):
        scene["speech_check"] = value
        write("job.json", job)
        with pytest.raises(ValueError):
            plan("job.json")


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://localhost",
        "http://example.org",
        "http://localhost@example.org",
        "http://127.0.0.1:70000",
        123,
    ],
)
def test_local_only(job, endpoint):
    write("factory.local.json", dict(vision_endpoint=endpoint))
    with pytest.raises(ValueError):
        environment()
    with pytest.raises(ValueError):
        semantic.ask([], [QUESTION], model="local", endpoint=endpoint)


def test_request(monkeypatch, tmp_path):
    image = tmp_path / "image.png"
    image.write_bytes(b"abc")
    opener = Mock()
    monkeypatch.setattr(semantic, "build_opener", lambda *args: opener)

    def send(rows, expected):
        body = dict(message=dict(content=json.dumps(rows)))
        opener.open.return_value = io.BytesIO(json.dumps(body).encode())
        questions = [
            dict(QUESTION, **{"is": expected}),
            {"ask": "How many edges?", "is": 73},
        ]
        semantic.ask([image], questions, model="local")
        req = opener.open.call_args.args[0]
        assert req.full_url == "http://127.0.0.1:11434/api/chat"
        return json.loads(req.data)

    rows = dict(
        q0=dict(reason="A cube is visible.", answer=True),
        q1=dict(reason="Three visible edges.", answer=3),
    )
    payload = send(rows, False)
    assert payload == send(rows, True)
    assert "73" not in json.dumps(payload)
    assert payload["think"] is False and payload["options"]["temperature"] == 0
    assert payload["messages"][0]["images"] == ["YWJj"]
    for bad in [
        {},
        dict(q0=rows["q0"]),
        dict(rows, q0=dict(reason="Visible.", answer=1)),
        dict(rows, q1=dict(reason="Visible.", answer=True)),
        dict(rows, q0=dict(answer=True)),
    ]:
        with pytest.raises(ValueError, match="Ollama"):
            send(bad, True)


def test_typed(monkeypatch):
    monkeypatch.setattr(
        semantic, "ask", lambda *a, **kw: [dict(reason="Visible.", answer=1)]
    )
    assert not semantic.verify([], [QUESTION])[0]["passed"]


def test_samples(job, tmp_path, monkeypatch):
    src = ff(
        tmp_path / "clip.mp4",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=s=64x64:r=10",
        "-frames:v",
        21,
    )
    checks = [
        dict(QUESTION, at="all"),
        dict(QUESTION, at=1, weight="prefer"),
        QUESTION,
        dict(QUESTION, at="start"),
    ]
    cache = Cache(tmp_path / "cache")
    calls = []

    def answer(images, questions, **kw):
        i = int(images[0].stem)
        assert kw["keep_alive"] == (0 if i == 20 else "5s")
        calls.append((i, len(questions)))
        return [dict(answer=i != 10, reason="Edges visible.") for q in questions]

    monkeypatch.setattr(semantic, "ask", Mock(side_effect=ConnectionError("offline")))
    assert (
        semantic.inspect(src, checks, environment(), cache)["unavailable"] == "offline"
    )
    monkeypatch.setattr(semantic, "ask", answer)
    report = semantic.inspect(src, checks, environment(), cache)
    assert report["unavailable"] is None
    assert report["failed_must"] == report["failed_prefer"] == 1
    assert [r["seconds"] for r in report["results"]] == [1, 1, 2, 0.1]
    assert semantic.inspect(src, checks, environment(), cache) == report
    assert calls == [(0, 1), (1, 1), (5, 1), (10, 2), (15, 1), (20, 2)]


class Fake:
    def __init__(self):
        self.seeds = []

    def generate(self, request, folder):
        settings = request["settings"]
        seed = settings["seed"]
        self.seeds.append(seed)
        if seed == 8:
            with Image.open(settings["image_start"]) as image:
                channel = 1 if len(self.seeds) == 4 else 0
                assert image.getpixel((0, 0))[channel] > 200
        color = {7: "red", 104736: "lime"}.get(seed, "blue")
        return ff(
            folder / "raw.mp4",
            "-f",
            "lavfi",
            "-i",
            f"color={color}:s=160x96:r=24",
            "-frames:v",
            settings["video_length"],
            "-c:v",
            "libx264",
        )


def test_dependent_uses_best(job, monkeypatch):
    first = job["scenes"][0]
    job["scenes"].append(
        dict(first, id="next", generation=dict(seed=8), previous_frame=True)
    )
    job["duration_seconds"] = 2
    first["checks"] = [QUESTION, dict(QUESTION, weight="prefer")]
    write("job.json", job)
    fake = Fake()

    def inspect(*args):
        return dict(
            results=[],
            failed_must=1,
            failed_prefer=int(len(fake.seeds) == 1),
            unavailable=None,
        )

    monkeypatch.setattr(semantic, "inspect", inspect)
    state = generation.execute(
        "job.json", provider=fake, continuity_policy="strict", retries=2
    )
    assert fake.seeds == [7, 104736, 209465, 8]
    assert state["status"] == "blocked"
    entry = state["scenes"][0]
    assert entry["attempts"][1]["path"] == entry["final"]
    assert entry["attempts"][1]["semantic"] == entry["semantic"]
    first.pop("checks")
    write("job.json", job)
    generation.execute("job.json", provider=fake)
    assert fake.seeds == [7, 104736, 209465, 8, 8]


@pytest.mark.parametrize("policy", [None, "strict"])
@pytest.mark.parametrize("kind", ["speech", "semantic"])
def test_unavailable(job, policy, kind):
    if kind == "speech":
        job["scenes"][0]["speech_check"] = "script"
    else:
        job["scenes"][0]["checks"] = [QUESTION]
    write("job.json", job)
    write("factory.local.json", dict(runs="work"))
    fake = Fake()
    state = generation.execute("job.json", provider=fake, continuity_policy=policy)
    assert fake.seeds == [7]
    assert (
        state[kind]["unavailable"]
        and state["warnings"][-1]["unavailable"][kind]
        and "passed" not in state[kind]
    )
    if policy:
        assert not state["attempts"][0]["eligible"]


@pytest.mark.parametrize("policy", [None, "report", "strict"])
def test_speech_alone(job, policy, monkeypatch):
    job["scenes"][0]["speech_check"] = "script"
    write("job.json", job)
    fake = Fake()

    def inspect(master, *args):
        failed = len(fake.seeds) == 1
        return dict(
            master=master, failed_must=int(failed), failed_prefer=0, unavailable=None
        )

    monkeypatch.setattr(generation.speech, "inspect", inspect)
    state = generation.execute("job.json", provider=fake, continuity_policy=policy)
    assert state["speech"]["master"] == state["master"]
    if policy == "strict":
        assert fake.seeds == [7, 104736]
        assert state["attempts"][0]["report"]["blocked"]
        assert state["attempts"][1]["eligible"]
    else:
        assert fake.seeds == [7]
        assert state["warnings"][-1]["speech"]["failed_must"] == 1


def test_rank_and_tail(job, tmp_path, monkeypatch):
    unit = dict(id="a", request=dict(settings=dict(seed=1)), checks=[QUESTION])
    snapshot = dict(units=[unit], continuity=dict(mode="strict", limit=3))
    qa = tmp_path / "qa.json"
    write(qa, dict(frames=20, fps=20, size=[64, 64], flags=[]))

    def render(current, i):
        return str(i), dict(qa=str(qa), alignment=["bad"] if i == 2 else [])

    monkeypatch.setattr(
        continuity, "assess", lambda u, e, s, *a: (dict(blocked=False, incidents=[]), s)
    )
    monkeypatch.setattr(
        semantic,
        "inspect",
        lambda src, *a: dict(
            results=[],
            failed_must=[2, 1, 0, 1][int(src)],
            failed_prefer=[0, 1, 0, 2][int(src)],
            unavailable=None,
        ),
    )
    src, entry, tail = generation.guarded(
        snapshot, unit, render, None, {}, tmp_path / "status.json"
    )
    assert src == tail == "1"
    assert entry["attempts"] == read(tmp_path / "attempts/0.json")


@pytest.mark.parametrize("policy", [None, "report", "strict"])
def test_failed_must_retries_only_in_strict(job, monkeypatch, policy):
    job["scenes"][0]["checks"] = [QUESTION, dict(QUESTION, weight="prefer")]
    write("job.json", job)
    fake = Fake()

    def answer(*args, **kwargs):
        return [
            dict(reason="Visible edges.", answer=len(fake.seeds) > 1),
            dict(reason="No edges.", answer=False),
        ]

    monkeypatch.setattr(semantic, "ask", answer)
    state = generation.execute(
        "job.json", provider=fake, continuity_policy=policy, retries=3
    )
    assert fake.seeds == ([7, 104736] if policy == "strict" else [7])
    assert state["status"] == "completed"
    assert state["semantic"]["failed_must"] == int(policy != "strict")
    assert state["warnings"][-1]["semantic"]["failed_prefer"] == 1
    if policy == "strict":
        assert [a["eligible"] for a in state["attempts"]] == [False, True]


def test_count_up_to_and_second_look(tmp_path, monkeypatch):
    src = ff(
        tmp_path / "clip.mp4",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=s=64x64:r=10",
        "-frames:v",
        41,
    )
    check = dict(ask="How many?", at="all", up_to=True, confirm=True, **{"is": 2})

    def counted(numbers):
        """Answer by frame number. A second look comes six frames away."""

        def answer(images, questions, **kw):
            name = images[0].stem
            index = int(name.split("-")[0])
            if name.endswith("-near"):
                index += -semantic.NEAR if index >= semantic.NEAR else semantic.NEAR
            return [dict(answer=numbers.get(index, 1), reason="Counted.")]

        monkeypatch.setattr(semantic, "ask", answer)
        folder = tmp_path / str(len(list(tmp_path.iterdir())))
        folder.mkdir()
        return semantic.sample(src, [check], folder, "local", "")[0]

    # Fewer is fine, somebody may stand behind another one.
    assert counted({0: 0, 20: 2})["passed"]
    # One odd answer is a doubt, the same answer a moment away is a fault.
    assert counted({20: 3})["passed"]
    failed = counted({20: 3, 14: 3})
    assert not failed["passed"] and failed["frame"] == 20
    assert not counted({0: 3, 6: 3})["passed"]


def test_span_needs_half_of_its_frames(tmp_path, monkeypatch):
    src = ff(
        tmp_path / "clip.mp4",
        *("-f", "lavfi", "-i", "testsrc2=s=64x64:r=10", "-frames:v", 41),
    )
    check = {"ask": "Is the mouth open?", "is": False, "at": [1, 3.5]}

    def run(faulty):
        monkeypatch.setattr(
            semantic,
            "ask",
            lambda images, questions, **kw: [
                dict(answer=int(images[0].stem) in faulty, reason="Seen.")
            ],
        )
        return semantic.sample(src, [check], tmp_path, "local", "")[0]

    assert run({15})["passed"]
    failed = run({15, 25})
    assert not failed["passed"] and failed["frame"] == 15 and failed["faults"] == 2


def test_pasted_portrait_is_retaken_without_portraits(tmp_path, monkeypatch):
    unit = dict(
        id="a",
        request=dict(settings=dict(seed=1)),
        checks=[QUESTION],
        opening_shows_cast=True,
    )
    qa = tmp_path / "qa.json"
    write(qa, dict(frames=20, fps=20, size=[64, 64], flags=[]))
    seen = []

    def render(current, i):
        seen.append(current.get("without_portraits", False))
        return str(i), dict(qa=str(qa))

    monkeypatch.setattr(
        continuity, "assess", lambda u, e, s, *a: (dict(blocked=False, incidents=[]), s)
    )

    def inspect(src, *args):
        row = dict(passed=src == "2", cause="portrait")
        return dict(
            results=[row],
            failed_must=int(src != "2"),
            failed_prefer=0,
            unavailable=None,
        )

    monkeypatch.setattr(semantic, "inspect", inspect)
    for shown, expected in ((True, [False, True, True]), (False, [False] * 3)):
        seen.clear()
        unit["opening_shows_cast"] = shown
        snapshot = dict(units=[unit], continuity=dict(mode="strict", limit=3))
        src, *_ = generation.guarded(
            snapshot, unit, render, None, {}, tmp_path / "status.json"
        )
        assert src == "2" and seen == expected
