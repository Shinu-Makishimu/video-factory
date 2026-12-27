import json
from pathlib import Path

import pytest
from test_episode import project

from video_factory.cli import main
from video_factory.generation import execute
from video_factory.postprocessing.media import ff
from video_factory.storage import digest, read, write


class Fake:
    def __init__(self, color):
        self.color = color
        self.calls = []

    def generate(self, request: dict, folder: Path) -> Path:
        settings = request["settings"]
        self.calls.append(settings["seed"])
        return ff(
            folder / "raw.mp4",
            "-f",
            "lavfi",
            "-i",
            f"color={self.color}:s=160x96:r=24",
            "-f",
            "lavfi",
            "-i",
            "sine=duration=6",
            "-frames:v",
            settings["video_length"],
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
        )


@pytest.fixture
def edit(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("VIDEO_FACTORY_CONFIG", raising=False)
    doc = project(tmp_path)
    doc["generation"]["native_audio"] = True
    doc["characters"] = {"A": {"appearance": "Blue coat"}}
    doc["scenes"][0]["dialogue"] = [
        dict(action_id="shot", speaker="A", language="English", text="Good day")
    ]
    write("job.json", doc)
    a = execute("job.json", provider=Fake("red"))["run_id"]
    b = execute("job.json", provider=Fake("blue"), fresh=True)["run_id"]

    def cli(*args, error=None):
        code = main(list(args))
        result = capsys.readouterr()
        if error:
            assert code and error in result.err, result
        else:
            assert not code, result.err
            return json.loads(result.out)

    return cli, a, b, doc


def test_history(edit, tmp_path):
    cli, a, b, doc = edit
    doc["scenes"][0]["id"] = "renamed"
    write("copy.json", doc)
    args = ["revise", a, "copy.json", "--parent", b]
    assert cli(*args, "--dry-run")["unresolved"]
    report = cli(*args, "--map-scene", "a=renamed", "--output", "r.json")
    assert report["calls"]["video"] == 0
    saved = cli("takes", "r.json", "--scene", "renamed")
    take = next(k for k, v in saved["takes"].items() if v["run"] == b)
    choice = [
        "r.json",
        "--scene",
        "renamed",
        "--component",
        "picture",
        "--reason",
        "timing",
    ]
    cli("approve", "r.json", "--scene", "b", "--note", "reviewed")
    cli("lock", *choice, "--range", "0", "0.5")
    cli("select", *choice, "--take", take, error="Locked")
    cli("unlock", *choice)
    rows = cli("select", *choice, "--take", take)["timeline"]
    assert rows[1]["approval"] == "stale" and rows[1]["conditional"]
    assert not rows[2]["conditional"]
    cli(
        "select",
        "r.json",
        "--scene",
        "renamed",
        "--component",
        "dialogue",
        "--action",
        "shot",
        "--take",
        take,
        "--reason",
        "test",
        error="mixed",
    )
    assert len(read("r.json")["decisions"]) == 4


def test_offline(edit, tmp_path, monkeypatch):
    cli, a, b, doc = edit
    parents = {
        p: digest(p)
        for run in (a, b)
        for p in Path("runs", run).rglob("*")
        if p.is_file()
    }
    cli("revise", a, "job.json", "--parent", b, "--output", "r.json")
    inventory = cli("takes", "r.json", "--scene", "b")["takes"]
    other = next(k for k, t in inventory.items() if t["run"] == b)
    cli(
        "select",
        "r.json",
        "--scene",
        "b",
        "--component",
        "picture",
        "--take",
        other,
        "--reason",
        "alt",
    )
    donor = ff(tmp_path / "voice.wav", "-f", "lavfi", "-i", "sine=duration=0.5")
    cli(
        "select",
        "r.json",
        "--scene",
        "a",
        "--component",
        "dialogue",
        "--action",
        "shot",
        "--file",
        "voice.wav",
        "--reason",
        "new line",
    )

    def interrupt(path, data):
        if path.name == "export.json":
            raise RuntimeError("interrupt promotion")
        write(path, data)

    monkeypatch.setattr("video_factory.revisions.execution.write", interrupt)
    cli("apply-revision", "r.json", error="interrupt promotion")
    monkeypatch.setattr("video_factory.revisions.execution.write", write)
    result = cli("apply-revision", "r.json")
    assert result["scenes"][1]["master_sha256"] == inventory[other]["sha256"]
    assert len(result["joins"]) == 2
    assert result["timeline"][0]["actions"][0]["samples"] == [0, 48000]
    assert result["approval"] == "NEEDS_REVIEW"
    assert cli("apply-revision", "r.json") == result
    assert all(digest(p) == sha for p, sha in parents.items())
    donor.write_bytes(b"bad")
    cli("apply-revision", "r.json", error="Changed selected asset")


def test_propagation(edit, monkeypatch):
    cli, a, b, doc = edit

    fake = Fake("red")
    monkeypatch.setattr("video_factory.revisions.execution.WanGP", lambda config: fake)
    doc["scenes"][0]["generation"]["seed"] = 55
    write("changed.json", doc)
    report = cli("revise", a, "changed.json", "--output", "new.json")
    assert report["calls"]["video"] == 2
    cli("apply-revision", "new.json", error="allow-provider")
    result = cli("apply-revision", "new.json", "--allow-provider")
    assert fake.calls == [55]
    assert result["timeline"][1]["selected"]["picture"]
    cli("revise", a, "job.json", "--parent", b, "--output", "alt.json")
    other = next(
        k
        for k, v in cli("takes", "alt.json", "--scene", "a")["takes"].items()
        if v["run"] == b
    )
    cli(
        "select",
        "alt.json",
        "--scene",
        "a",
        "--component",
        "picture",
        "--take",
        other,
        "--reason",
        "alt",
    )
    result = cli("apply-revision", "alt.json", "--allow-provider")
    assert fake.calls == [55, 2]
    assert result["timeline"][1]["work"] == "resolve new master"
    cli(
        "lock",
        "alt.json",
        "--scene",
        "b",
        "--component",
        "picture",
        "--reason",
        "preserve",
    )
    locked = cli("apply-revision", "alt.json")
    assert locked["joins"][0]["protected_mismatch"]
    assert fake.calls == [55, 2]


def test_binding_order(tmp_path, monkeypatch):
    from PIL import Image

    from video_factory.planner import plan
    from video_factory.providers.h3 import check_resolved

    monkeypatch.chdir(tmp_path)
    doc = project(tmp_path)
    Image.new("RGB", (160, 96), "green").save("two.png")
    doc["assets"]["other"] = "two.png"
    scene = doc["scenes"][0]
    scene["references"] = [
        dict(asset="still", role="character", description="actor"),
        dict(asset="other", role="environment", description="set"),
    ]
    write("job.json", doc)
    request = plan("job.json")["units"][0]["request"]
    settings = request["settings"]
    assert check_resolved(request, settings)["opening"] == digest("still.png")
    with pytest.raises(ValueError, match="bindings"):
        check_resolved(request, dict(settings, image_refs=settings["image_refs"][::-1]))
    with pytest.raises(ValueError, match="opening"):
        check_resolved(request, dict(settings, image_start=None))


def test_legacy_and_mapping(edit, tmp_path):
    cli, a, b, doc = edit
    state = read(Path("runs", a, "status.json"))
    old = Path(state["scenes"][0]["master"]).parents[4] / "master.json"
    saved = read(old)
    write(old, dict(path=saved["path"], sha256=saved["sha256"]))
    before = digest(old)
    doc["scenes"][0]["actions"][0]["id"] = "new"
    doc["scenes"][0]["dialogue"][0]["action_id"] = "new"
    write("job.json", doc)
    assert cli("revise", a, "job.json", "--dry-run")["unresolved"]
    report = cli(
        "revise",
        a,
        "job.json",
        "--map-action",
        "a:shot=new",
        "--reviewer",
        "2",
        "--output",
        "old.json",
    )
    assert report["calls"]["video"] == 0
    output = cli("apply-revision", "old.json")
    assert output["scenes"][0]["master_sha256"] == saved["sha256"]
    assert digest(old) == before


def test_fractional_track(tmp_path, monkeypatch, capsys):
    from video_factory.audio.master import pcm_hash

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("VIDEO_FACTORY_CONFIG", raising=False)
    ff(
        tmp_path / "input.mp4",
        "-f",
        "lavfi",
        "-i",
        "color=red:s=160x96:r=24",
        "-frames:v",
        25,
    )
    ff(tmp_path / "audio.wav", "-f", "lavfi", "-i", "sine=sample_rate=44100:duration=3")
    doc = dict(
        version=4,
        title="Track",
        duration_seconds=50 / 24,
        soundtrack=dict(file="audio.wav"),
        scenes=[
            dict(id=i, duration_seconds=25 / 24, finish=dict(source="input.mp4"))
            for i in ("one", "two")
        ],
    )
    write("track.json", doc)
    parent = execute("track.json")
    assert main(["revise", parent["run_id"], "track.json", "--output", "r.json"]) == 0
    a, b = read("r.json")["timeline"]
    assert a["samples"][1] == b["samples"][0] == round(44100 * 25 / 24)
    capsys.readouterr()
    assert main(["apply-revision", "r.json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert pcm_hash(parent["final"]) == pcm_hash(result["final"])


def test_single_multipart(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("VIDEO_FACTORY_CONFIG", raising=False)
    doc = project(tmp_path)
    doc["scenes"] = doc["scenes"][:1]
    doc["duration_seconds"] = doc["scenes"][0]["duration_seconds"] = 21
    write("one.json", doc)
    fake = Fake("red")
    result = execute("one.json", provider=fake)
    assert fake.calls == [1, 2]
    write("copy.json", doc)
    assert main(["revise", result["run_id"], "copy.json", "--output", "r.json"]) == 0
    revision = read("r.json")
    take = revision["takes"][revision["timeline"][0]["previous"]]
    assert [c["retained_frames"] for c in take["evidence"]["clips"]] == [480, 24]
    assert main(["approve", "r.json", "--scene", "a", "--note", "viewed"]) == 0
    capsys.readouterr()
    assert main(["apply-revision", "r.json"]) == 0
    export = json.loads(capsys.readouterr().out)
    assert export["approval"] == "APPROVED"
    assert read(export["qa"])["frames"] == 504
