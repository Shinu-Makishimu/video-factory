"""Films in seconds without a GPU, in the files and answers of the real factory.

The check of a direction is the real one. The title chooses what goes wrong:
"Slow" never ends, "Broken" fails while filming.
"""

import json
import runpy
import subprocess
import sys
import time
import uuid
from pathlib import Path

import cv2
import numpy as np

REPO = Path(__file__).parents[2]
sys.path.insert(0, str(REPO / "src"))

module, *args = sys.argv[1:]


def option(name, default=None):
    return args[args.index(name) + 1] if name in args else default


def say(text):
    print(text, file=sys.stderr, flush=True)


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf8")


def fail(reason):
    say(json.dumps({"command": args[0], "errors": [reason]}, ensure_ascii=False))
    raise SystemExit(1)


def video(path, seconds):
    path.parent.mkdir(parents=True, exist_ok=True)
    source = f"testsrc=size=320x180:rate=24:duration={seconds}"
    command = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", source]
    subprocess.run([*command, "-pix_fmt", "yuv420p", str(path)], check=True)


def write():
    out = Path(option("--out"))
    plot = Path(option("--story-file")).read_text(encoding="utf8")
    say("Читаю сюжет")
    if "--rewrite" in args:
        out.write_text(f"Переписано: {plot}", encoding="utf8")
        return dict(written=str(out), plot=out.read_text(encoding="utf8"))
    doc = json.loads((REPO / "examples/direction.json").read_text(encoding="utf8"))
    doc["title"] = "Written film"
    doc["format"] = option("--format")
    # The arguments are shown in the file, so that a test can read them.
    doc["style"] = " ".join(a for a in args if not Path(a).is_absolute())
    save(out, doc)
    out.with_suffix(".story.txt").write_text("Замысел", encoding="utf8")
    return dict(written=str(out), title=doc["title"])


def direct():
    from video_factory.director.produce import direct as real

    path = Path(args[1])
    result = real(path, until="lint")
    folder = Path(result["folder"])
    slow = result["title"] == "Slow"
    rows = []
    for number, name in enumerate(result["keyframes"]):
        picture = folder / f"{name}.png"
        folder.mkdir(parents=True, exist_ok=True)
        frame = np.full((180, 320, 3), 60 + 40 * number, np.uint8)
        cv2.imencode(".png", frame)[1].tofile(picture)
        ok = number != 1
        answer = dict(ask="Is the cup empty?", expected=True, answer=ok, passed=ok)
        rows.append(
            dict(id=name, path=str(picture), take=0, ok=ok, answers=[answer], failed=[])
        )
        save(folder / "storyboard.json", rows)
        say(f"Кадр {name}")
        time.sleep(0.2)
    if slow:
        time.sleep(600)
    if option("--until") == "storyboard":
        return result
    run = uuid.uuid4().hex
    home = folder.parents[1] / run
    save(home / "plan.json", dict(source=str(folder / "scenario.json")))
    scenes = []
    for number, shot in enumerate(result["shots"]):
        save(home / "status.json", dict(status="running", attempt=0, scenes=scenes))
        say(f"Шот {shot['id']}")
        if result["title"] == "Broken":
            fail("Видеокарте не хватило памяти")
        clip = home / f"{shot['id']}.mp4"
        video(clip, 1)
        weak = number == 1
        question = dict(ask="Is she alone?", expected=True, answer=not weak)
        question.update(passed=not weak, seconds=2.5)
        scenes.append(
            dict(
                id=shot["id"],
                master=str(clip),
                attempts=[{}] * (1 + weak),
                continuity=dict(blocked=weak),
                semantic=dict(results=[question]),
            )
        )
    save(home / "status.json", dict(status="blocked", attempt=0, scenes=scenes))
    film = Path(option("--out", folder)) / f"{path.stem}.mp4"
    video(film, 2)
    result.update(run_id=run, status="blocked", film=str(film), storyboard=rows)
    result.update(weak_shots=[scenes[1]["id"]], levels=[1], foley=[1, 2])
    result.update(mute_beats=[dict(shot=scenes[0]["id"], beat=1)])
    save(folder / "report.json", result)
    print(json.dumps(result, ensure_ascii=False))
    raise SystemExit(2)


if module == "video_factory.writer":
    print(json.dumps(write(), ensure_ascii=False))
elif args[0] == "doctor":
    answer = dict(python="3.12", gpu="Test GPU", missing_weights=[], ready=True)
    print(json.dumps(answer))
elif option("--until") == "lint":
    sys.argv = [module, *args]
    runpy.run_module(module, run_name="__main__")
else:
    print(json.dumps(direct(), ensure_ascii=False))
