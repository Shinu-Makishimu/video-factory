"""Write a direction file or rewrite a plot with a local model."""

import argparse
import base64
import io
import json
import math
import os
import random
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory

from jsonschema import Draft202012Validator
from PIL import Image

from video_factory.storage import DATA, environment, read, write

from .director import lint
from .director.document import FPS, MAX_DURATION, SIZES, words
from .writer_shots import direct_story, takes
from .writer_story import (
    MAX_SEED,
    MAX_TAKE,
    STORY,
    TARGET_MIN,
    TEXT,
    Rejected,
    array,
    bounds,
    check_story,
    cyrillic,
    quotes,
    record,
    set_times,
    speech_seconds,
)

PLOT_RULES = "docs/writer-plot-prompt.md"
STORY_RULES = "docs/writer-story-prompt.md"
ENDPOINT = "http://127.0.0.1:11434"
KINDS = {"character": "персонаж", "environment": "фон", "prop": "предмет"}
MAX_REVIEWS = 2
REVIEW = """Сверь свою историю с замыслом пользователя. Ты строгий редактор.
Верни JSON {"facts": [...]}: по порядку каждый факт и каждое событие замысла.
Каждый глагол замысла — отдельный факт: вздохнул, ушёл, вернулся, надел.
fact: сам факт. where: в какой сцене и событии его видно. shown: true или false.
fix: если false, чего не хватает и как исправить, иначе пустая строка.
Факт показан, только если он происходит в what или звучит в line. Если герой
поступает вопреки своей реплике, это false. Описания места, света, стиля и внешности
показаны, если они есть в places, style или characters.
Не требуй того, чего в замысле нет."""


VERDICT = record(
    facts=array(record(fact=TEXT, where=TEXT, shown={"type": "boolean"}, fix=TEXT))
)
PLOT = record(
    title=TEXT,
    style=TEXT,
    characters=array(record(name=TEXT, look=TEXT), minItems=1),
    scenes=array(
        record(
            place=TEXT,
            events=array(record(what=TEXT, speaker=TEXT, line=TEXT), minItems=1),
        ),
        minItems=1,
    ),
)


def choose_seed(seed):
    if seed is None:
        return random.randint(0, MAX_SEED)
    if not 0 <= seed <= MAX_SEED:
        raise ValueError(f"Choose a seed from 0 to {MAX_SEED}")
    return seed


def picture(kind, value):
    """Parse NAME=PATH, or a bare path whose stem becomes the name."""
    name, sep, path = value.partition("=")
    if not sep:
        name, path = Path(value).stem, value
    path = Path(path).expanduser().resolve()
    if not name.strip() or not path.is_file():
        raise ValueError(f"Picture not found: {value}")
    with Image.open(path) as image:
        image.verify()
    return dict(kind=kind, name=name.strip(), path=path)


def request_text(story, pictures, duration=None):
    lines = [story.strip()]
    if cyrillic(story):
        lines.append("Поля title, name и what пиши по-русски.")
    if duration:
        lines.append(f"Сумма длительностей событий: {duration} секунд.")
    if pictures:
        lines.append("Картинки:")
        lines += [f"{p['alias']} — {KINDS[p['kind']]}: {p['name']}" for p in pictures]
    else:
        lines.append("Картинок нет.")
    return "\n".join(lines)


def encode(path, side=768):
    with Image.open(path) as image:
        if image.has_transparency_data:
            image = image.convert("RGBA")
            backdrop = Image.new("RGBA", image.size, (200, 200, 200, 255))
            image = Image.alpha_composite(backdrop, image)
        image = image.convert("RGB")
        image.thumbnail((side, side))
        buffer = io.BytesIO()
        image.save(buffer, "JPEG", quality=90)
    return base64.b64encode(buffer.getvalue()).decode()


def budget(story, duration):
    """Size the story and context in tokens."""
    answer = 3000 + 40 * max(duration or 60, len(story.split())) + len(story) // 2
    # Rules, pictures and the previous draft share the context with the answer.
    return answer, 8000 + 2 * answer


def call(endpoint, route, body=None, timeout=1800):
    request = urllib.request.Request(
        endpoint.rstrip("/") + route,
        json.dumps(body).encode() if body is not None else None,
        {"Content-Type": "application/json"},
    )
    # A system proxy must not intercept the local model.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:300]
        raise RuntimeError(f"Ollama rejected {route}: {detail}") from exc
    except OSError as exc:
        raise RuntimeError(f"Ollama is not reachable at {endpoint}: {exc}") from exc


def parse(text):
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise Rejected("В ответе нет JSON-объекта")
    try:
        return json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise Rejected(f"Синтаксическая ошибка JSON: {exc}") from exc


def outline_text(story):
    names = {c["id"]: c["name"] for c in story["characters"]}
    lines = [story["title"], ""]
    clock = 0
    for number, scene in enumerate(story["scenes"], 1):
        length = sum(b["seconds"] for b in scene["beats"])
        lines.append(
            f"Сцена {number}. {scene['place']}, {clock}–{clock + length} с. "
            f"В начале: {', '.join(names[c] for c in scene['present']) or 'никого'}"
        )
        clock += length
        for beat in scene["beats"]:
            speech = (
                f" {names[beat['speaker']]}: «{beat['line']}»" if beat["line"] else ""
            )
            lines.append(f"  [{beat['seconds']} с] {beat['what']}{speech}")
        lines.append("")
    return "\n".join(lines)


def check_plot(plot, pictures, source, duration=None):
    """Tidy a rewritten draft in place and collect what the model must fix."""
    problems = []
    pictured = {p["name"] for p in pictures if p["kind"] == "character"}
    for person in plot["characters"]:
        person["name"] = person["name"].strip()
        if person["name"] in pictured:
            person["look"] = ""  # The picture is the only source of the look.
    names = [p["name"] for p in plot["characters"]]
    if len(set(names)) != len(names) or "" in names:
        problems.append("Имена героев пустые или повторяются")
    if lost := pictured - set(names):
        problems.append(f"Нет героев с картинками: {sorted(lost)}. Имена не меняй")
    events = [e for scene in plot["scenes"] for e in scene["events"]]
    for number, event in enumerate(events, 1):
        event["speaker"] = event["speaker"].strip()
        # Quotes mark exact speech in the finished text, so they cannot nest.
        for key in ("what", "line"):
            event[key] = re.sub('[«»"“”„]', "", event[key]).strip()
        if bool(event["line"]) != bool(event["speaker"]):
            problems.append(f"Событие {number}: заполни speaker и line или ни одного")
        if event["speaker"] and event["speaker"] not in names:
            problems.append(f"Событие {number}: нет героя {event['speaker']}")
        if not event["what"] and not event["line"]:
            problems.append(f"Событие {number}: пустое")
        if speech_seconds(event["line"]) > MAX_TAKE:
            problems.append(f"Событие {number}: раздели длинную реплику")
    speech = " ".join(e["line"] for e in events if e["line"])
    position = 0
    for line in quotes(source):
        found = speech.find(line, position)
        if found < 0:
            problems.append(f"Нет дословно или не по порядку: «{line}»")
        else:
            position = found + len(line)
    if duration:
        limits = [bounds(e["line"]) for e in events]
        low, high = map(sum, zip(*limits))
        if low > duration:
            problems.append(
                f"Сценарий займёт не меньше {low} с, а ролик {duration} с. Сократи "
                "или объедини события, реплики пользователя сохрани"
            )
        elif high < duration:
            problems.append(
                f"Событий хватит только на {high} с из {duration}. Добавь около "
                f"{math.ceil((duration - high) / TARGET_MIN)} простых событий по смыслу"
            )
    if problems:
        raise Rejected("; ".join(problems))


def plot_text(plot):
    """Render a plot the way the story stage and the user expect to read it."""
    lines = [plot["title"].strip(), "", f"Стиль: {plot['style'].strip()}", "", "Герои:"]
    for person in plot["characters"]:
        look = person["look"].strip()
        lines.append(f"- {person['name']}" + (f": {look}" if look else ""))
    for number, scene in enumerate(plot["scenes"], 1):
        lines += ["", f"Сцена {number}. {scene['place'].strip()}"]
        for event in scene["events"]:
            text = event["what"]
            if event["line"]:
                if text and text[-1] not in ".!?…":
                    text += "."
                text = f"{text} {event['speaker']} говорит: «{event['line']}»".strip()
            lines.append(f"- {text}")
    return "\n".join(lines) + "\n"


class Writer:
    """One conversation setup shared by the story and shot stages."""

    def __init__(self, model, endpoint, seed, context, attempts, log):
        self.model, self.endpoint, self.seed = model, endpoint, seed
        self.context, self.attempts, self.log = context, attempts, log
        self.count = 0

    def ask(self, messages, schema, limit):
        self.count += 1
        reply = call(
            self.endpoint,
            "/api/chat",
            dict(
                model=self.model,
                messages=messages,
                stream=False,
                think=False,
                format=schema,
                options=dict(
                    temperature=0.4,
                    num_ctx=self.context,
                    num_predict=limit,
                    seed=(self.seed + self.count) % (MAX_SEED + 1),
                ),
            ),
        )
        return reply["message"]["content"], reply.get("done_reason") == "length"

    def refine(self, base, schema, limit, accept):
        """Ask until accept(value, draft, last) returns, feeding problems back."""
        validator = Draft202012Validator(schema)
        messages = base
        for attempt in range(1, self.attempts + 1):
            text, cut = self.ask(messages, schema, limit)
            draft = dict(role="assistant", content=text)
            try:
                if cut:
                    raise Rejected("Ответ оборван. Пиши короче")
                value = parse(text)
                errors = [
                    f"{p.json_path}: {p.message}" for p in validator.iter_errors(value)
                ]
                if errors:
                    raise Rejected("; ".join(errors))
                return accept(value, draft, attempt == self.attempts)
            except Rejected as exc:
                self.log(f"  на правку: {exc}")
                error = exc
                # Keep only the latest draft so the context cannot overflow.
                messages = base + [
                    draft,
                    dict(
                        role="user",
                        content=f"Проверка не пройдена: {exc}\n"
                        "Исправь это, остальное сохрани, и верни весь JSON целиком.",
                    ),
                ]
        raise ValueError(f"Попытки закончились ({self.attempts}). Осталось: {error}")


def unload(endpoint, model, log):
    """Free the GPU for rendering."""
    try:
        call(endpoint, "/api/generate", dict(model=model, keep_alive=0), 30)
    except RuntimeError as exc:
        log(str(exc))


def rewrite(
    source,
    pictures,
    model,
    *,
    endpoint,
    duration,
    seed,
    attempts,
    log=lambda text: None,
):
    """Turn a rough draft into a plot split into scenes, as readable text."""
    seed = choose_seed(seed)
    limit, context = budget(source, duration)
    writer = Writer(model, endpoint, seed, context, attempts, log)
    lines = ["ЧЕРНОВИК", source.strip(), ""]
    if duration:
        lines.append(f"Длительность ролика: {duration} секунд.")
    for item in pictures:
        lines.append(f"Есть картинка, {KINDS[item['kind']]}: {item['name']}")

    def accept(plot, draft, last):
        check_plot(plot, pictures, source, duration)
        return plot

    try:
        log("Переписываю черновик")
        rules = (DATA / PLOT_RULES).read_text(encoding="utf8")
        base = [
            dict(role="system", content=rules),
            dict(role="user", content="\n".join(lines)),
        ]
        return plot_text(writer.refine(base, PLOT, limit, accept))
    finally:
        unload(endpoint, model, log)


def compose(
    source,
    pictures,
    target,
    model,
    *,
    endpoint=ENDPOINT,
    duration=None,
    aspect="9:16",
    seed=None,
    attempts=4,
    vision=True,
    reviews=MAX_REVIEWS,
    log=lambda text: None,
):
    """Return the direction and a readable outline of its story."""
    for i, item in enumerate(pictures, 1):
        item["alias"] = f"image_{i}.png"
    if len(pictures) > 9:
        raise ValueError("At most nine pictures are supported")
    given = quotes(source)
    if any(not words(line) for line in given):
        raise ValueError("В сюжете остались пустые реплики «...». Впишите текст")
    needed = sum(speech_seconds(line) for line in given)
    if duration and needed > duration:
        raise ValueError(
            f"Реплики займут около {needed} с, а ролик {duration} с. "
            "Сократите текст или увеличьте --duration"
        )
    seed = choose_seed(seed)
    limit, context = budget(source, duration)
    writer = Writer(model, endpoint, seed, context, attempts, log)
    user = dict(role="user", content=request_text(source, pictures, duration))
    if pictures and vision:
        shown = call(endpoint, "/api/show", dict(model=model))
        if "vision" in shown.get("capabilities", []):
            user["images"] = [encode(p["path"]) for p in pictures]
            user["content"] += "\nИзображения приложены в том же порядке."
        else:
            log("Модель не видит картинки, использую только их названия")
    rules = (DATA / STORY_RULES).read_text(encoding="utf8")
    base = [dict(role="system", content=rules), user]
    accepted = None

    def accept_story(story, draft, last):
        nonlocal accepted, reviews
        check_story(story, pictures, source)
        gap = set_times(story, duration)
        if gap:
            silent = max(1, math.ceil(abs(gap) / TARGET_MIN))
            raise Rejected(
                f"История короче ролика на {gap} с. Добавь около {silent} событий без "
                "речи: взгляды, жесты, реакции, действия с предметами"
                if gap > 0
                else f"История длиннее ролика на {-gap} с. Убери или объедини около "
                f"{silent} событий без речи"
            )
        accepted = story, list(takes(story))
        if reviews > 0 and not last:
            reviews -= 1
            log("  сверяю с замыслом")
            verdict, _ = writer.ask(
                base + [draft, dict(role="user", content=REVIEW)], VERDICT, limit
            )
            try:
                missing = gaps(verdict)
            except (ValueError, KeyError, TypeError):
                log("  сверка не удалась, проверьте историю сами")
                return accepted
            if missing:
                raise Rejected(f"История не передаёт замысел. {missing}")
        return accepted

    try:
        log("Пишу историю")
        try:
            story, plan = writer.refine(base, STORY, limit, accept_story)
        except ValueError:
            if not accepted:
                raise
            log("  беру последний верный вариант, проверьте его сами")
            story, plan = accepted
        doc = direct_story(writer, story, plan, pictures, target, aspect, seed)
    finally:
        unload(endpoint, model, log)
    return doc, outline_text(story)


def gaps(text):
    """List the facts a review marked as missing."""
    facts = json.loads(text)["facts"]
    return "; ".join(f"{f['fact']}: {f['fix']}" for f in facts if not f["shown"])


def choose_model(name, endpoint):
    name = (
        name or os.getenv("SCENARIO_WRITER_MODEL") or environment().get("writer_model")
    )
    if name:
        return name
    installed = [m["name"] for m in call(endpoint, "/api/tags", timeout=10)["models"]]
    raise ValueError(
        "Choose a model with --model or writer_model in factory.local.json. "
        f"Installed: {installed}"
    )


def publish(target, doc, outline_path, outline):
    """Stage both files and lint the serialized JSON relative to its destination."""
    with TemporaryDirectory(dir=target.parent) as folder:
        draft = Path(folder) / "direction.json"
        text = Path(folder) / "outline.txt"
        backup = Path(folder) / "previous.txt"
        write(draft, doc)
        text.write_text(outline, encoding="utf8")
        _, reviewed, _, _ = lint(target, read(draft))
        if outline_path.exists():
            outline_path.replace(backup)
        try:
            text.replace(outline_path)
            draft.replace(target)
        except OSError:
            if backup.exists():
                backup.replace(outline_path)
            else:
                outline_path.unlink(missing_ok=True)
            raise
    return reviewed


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf8")
    parser = argparse.ArgumentParser(
        prog="scenario-writer",
        description="Write a validated direction file from a plot and pictures.",
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("story", nargs="?", help="plot in plain words")
    source.add_argument("--story-file", type=Path, help="UTF-8 text file with the plot")
    pair = "NAME=PATH"
    parser.add_argument("--character", action="append", default=[], metavar=pair)
    parser.add_argument("--background", action="append", default=[], metavar=pair)
    parser.add_argument("--prop", action="append", default=[], metavar=pair)
    parser.add_argument("--duration", type=int, help="seconds")
    parser.add_argument("--format", choices=SIZES, dest="aspect")
    parser.add_argument("--out", type=Path, help="default: private/scenario-TIME.json")
    parser.add_argument("--force", action="store_true", help="overwrite --out")
    parser.add_argument("--model", help="Ollama model name")
    parser.add_argument("--endpoint", default=ENDPOINT)
    parser.add_argument("--seed", type=int, help="video seed, random by default")
    parser.add_argument("--attempts", type=int, default=4)
    parser.add_argument("--no-vision", action="store_true", help="do not show pictures")
    parser.add_argument(
        "--no-review", action="store_true", help="skip the comparison with the plot"
    )
    parser.add_argument(
        "--rewrite",
        action="store_true",
        help="only turn a rough draft into a clear plot, saved as text",
    )
    args = parser.parse_args(argv)

    def log(text):
        print(text, file=sys.stderr, flush=True)

    try:
        if (
            args.duration is not None
            and not TARGET_MIN <= args.duration <= MAX_DURATION
        ):
            raise ValueError(
                f"Choose a duration from {TARGET_MIN} to {MAX_DURATION} seconds"
            )
        if args.attempts < 1:
            raise ValueError("Attempts must be positive")
        args.seed = choose_seed(args.seed)
        story = args.story or args.story_file.read_text(encoding="utf-8-sig")
        if not story.strip():
            raise ValueError("Empty plot")
        pictures = (
            [picture("character", v) for v in args.character]
            + [picture("environment", v) for v in args.background]
            + [picture("prop", v) for v in args.prop]
        )
        target = args.out or Path("private") / time.strftime(
            "plot-%Y%m%d-%H%M%S.txt" if args.rewrite else "scenario-%Y%m%d-%H%M%S.json"
        )
        target = target.resolve()
        outline_path = target.with_suffix(".story.txt")
        if args.story_file and args.story_file.resolve() in (target, outline_path):
            raise ValueError("--out would overwrite the plot. Choose another name")
        for path in (target,) if args.rewrite else (target, outline_path):
            if path.exists() and (not args.force or not path.is_file()):
                raise ValueError(f"{path} exists. Choose another --out or add --force")
        target.parent.mkdir(parents=True, exist_ok=True)
        model = choose_model(args.model, args.endpoint)
        log(f"Model: {model}")
        if args.rewrite:
            text = rewrite(
                story,
                pictures,
                model,
                endpoint=args.endpoint,
                duration=args.duration,
                seed=args.seed,
                attempts=args.attempts,
                log=log,
            )
            with TemporaryDirectory(dir=target.parent) as folder:
                draft = Path(folder) / "plot.txt"
                draft.write_text(text, encoding="utf8")
                draft.replace(target)
            print(json.dumps(dict(written=str(target), plot=text), ensure_ascii=False))
            return 0
        doc, outline = compose(
            story,
            pictures,
            target,
            model,
            endpoint=args.endpoint,
            duration=args.duration,
            aspect=args.aspect or "9:16",
            seed=args.seed,
            attempts=args.attempts,
            vision=not args.no_vision,
            reviews=0 if args.no_review else MAX_REVIEWS,
            log=log,
        )
        reviewed = publish(target, doc, outline_path, outline)
        print(
            json.dumps(
                dict(
                    written=str(target),
                    title=doc["title"],
                    shots=len(reviewed),
                    duration_seconds=round(sum(s["frames"] for s in reviewed) / FPS, 2),
                    story=str(outline_path),
                ),
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0
    except (ValueError, RuntimeError, OSError) as exc:
        log(f"Error: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
