"""Turn a plot and reference pictures into a validated scenario with a local LLM.

The model first writes a story split into scenes and beats. The story is timed and
checked here, and problems go back to the model. The model then describes the shots
of each scene separately. The scenario JSON itself is assembled by this module.

With --rewrite the model only turns a rough draft into a clear plot to review first.
"""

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
import uuid
from pathlib import Path

from PIL import Image

from video_factory.planner import plan
from video_factory.storage import DATA, environment, write

PLOT_RULES = "docs/writer-plot-prompt.md"
STORY_RULES = "docs/writer-story-prompt.md"
SCENE_RULES = "docs/writer-scene-prompt.md"
ENDPOINT = "http://127.0.0.1:11434"
SIZES = {"9:16": (576, 1024), "16:9": (1024, 576), "1:1": (768, 768)}
KINDS = {"character": "персонаж", "environment": "фон", "prop": "предмет"}
IGNORE = {
    "character": "Match face, hair, body and clothes. Ignore the picture background and pose",
    "environment": "Match layout, objects and colors. Ignore any people in the picture",
    "prop": "Match shape, color and material. Ignore the picture background",
}
MAX_SCENE = 20
MIN_BEAT = 3
MAX_SILENT = 7
MAX_WORDS = 36
MAX_REVIEWS = 2
NEGATIVE = [
    "on-screen text",
    "extra limbs",
    "duplicate people",
    "duplicate objects",
    "scene cuts",
    "background music",
]
REVIEW = """Сверь свою историю с замыслом пользователя. Ты строгий редактор.
Верни JSON {"facts": [...]}: по порядку каждый факт и каждое событие замысла.
fact: сам факт. where: в какой сцене и событии его видно. shown: true или false.
fix: если false, чего не хватает и как исправить, иначе пустая строка.
Факт показан, только если он происходит в what или звучит в line. Если герой
поступает вопреки своей реплике, это false. Описания места, света, стиля и внешности
показаны, если они есть в places, visual_style или characters.
Не требуй того, чего в замысле нет."""


def record(**fields):
    return {"type": "object", "properties": fields, "required": list(fields)}


def array(items, **limits):
    return {"type": "array", "items": items, **limits}


TEXT = {"type": "string"}
VERDICT = record(
    facts=array(record(fact=TEXT, where=TEXT, shown={"type": "boolean"}, fix=TEXT))
)
STORY = record(
    title=TEXT,
    language=TEXT,
    visual_style=TEXT,
    characters=array(record(id=TEXT, name=TEXT, appearance=TEXT, picture=TEXT)),
    places=array(record(id=TEXT, description=TEXT, lighting=TEXT, picture=TEXT)),
    props=array(record(id=TEXT, description=TEXT, start=TEXT, picture=TEXT)),
    scenes=array(
        record(
            place=TEXT,
            cast=array(TEXT),
            props=array(TEXT),
            beats=array(
                record(
                    what=TEXT,
                    actors=array(TEXT),
                    speaker=TEXT,
                    line=TEXT,
                    seconds={"type": "integer"},
                ),
                minItems=1,
            ),
        ),
        minItems=1,
    ),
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


def shots(count):
    """Schema for the direction of a scene with this many beats."""
    return record(
        opening_composition=TEXT,
        camera=TEXT,
        actions=array(
            record(
                action=TEXT,
                emotion=TEXT,
                changes=array(record(prop=TEXT, to=TEXT)),
            ),
            minItems=count,
            maxItems=count,
        ),
        ending_composition=TEXT,
    )


class Rejected(ValueError):
    """The scenario is unusable, with a reason the model can act on."""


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
    if duration:
        lines.append(
            f"Длительность: {duration} секунд, это примерно "
            f"{max(1, round(duration / 15))} сцен по 15 секунд."
        )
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


def relative(path, folder):
    try:
        return Path(os.path.relpath(path, folder)).as_posix()
    except ValueError:  # Windows: different drives
        return path.as_posix()


def words(text):
    return re.findall(r"\w+", text.lower())


def squash(text):
    """Compare wording regardless of case, punctuation and spacing."""
    return "".join(words(text))


def quotes(story):
    """Lines the user wrote out: quoted text after a colon or a dash."""
    found = re.findall(r"[:—–-]\s*(?:«([^»]+)»|\"([^\"]+)\"|“([^”]+)”)", story)
    return [text for match in found for text in match if text]


def speech_seconds(line):
    return max(MIN_BEAT, math.ceil(len(words(line)) / 2) + 1) if line else 0


def known_ids(items, label, problems):
    ids = [item["id"] for item in items]
    for name in ids:
        if not re.fullmatch(r"[A-Za-z0-9_]+", name):
            problems.append(f"{label}: id «{name}» — только латиница, цифры и _")
    if len(set(ids)) != len(ids):
        problems.append(f"{label}: id повторяются")
    return set(ids)


def check_story(story, pictures, source):
    """Collect every problem at once so the model can fix them together."""
    problems = []
    groups = {
        "character": ("Герои", story["characters"]),
        "environment": ("Места", story["places"]),
        "prop": ("Предметы", story["props"]),
    }
    ids = {k: known_ids(items, name, problems) for k, (name, items) in groups.items()}
    kinds = {p["alias"]: p["kind"] for p in pictures}
    used = []
    for kind, (label, items) in groups.items():
        for item in items:
            alias = item["picture"] = item["picture"].strip()
            if alias and kinds.get(alias) != kind:
                problems.append(f"{label}, {item['id']}: картинка {alias} не подходит")
            elif alias:
                used.append(alias)
            for key in ("appearance", "description", "lighting", "start"):
                if key in item and not item[key].strip():
                    problems.append(f"{label}, {item['id']}: пустое поле {key}")
                elif re.search("[а-яё]", item.get(key, ""), re.I):
                    problems.append(f"{label}, {item['id']}: {key} пиши на английском")
    for item in pictures:
        if used.count(item["alias"]) != 1:
            problems.append(
                f"Картинку {item['alias']} ({item['name']}) нужно использовать "
                f"ровно один раз, сейчас {used.count(item['alias'])}"
            )
    for key in ("title", "language", "visual_style"):
        if not story[key].strip():
            problems.append(f"Пустое поле {key}")
    given = quotes(source)
    spoken = []
    seen = {"character": set(), "environment": set(), "prop": set()}
    for number, scene in enumerate(story["scenes"], 1):
        where = f"Сцена {number}"
        seen["environment"].add(scene["place"])
        seen["prop"].update(scene["props"])
        for beat in scene["beats"]:
            beat["line"] = beat["line"].strip(' «»"“”\n')
            beat["speaker"] = beat["speaker"].strip()
            people = [*beat["actors"], *filter(None, [beat["speaker"]])]
            # Anyone acting is in the shot, whether or not the model listed them.
            scene["cast"] += [p for p in people if p not in scene["cast"]]
            if bool(beat["line"]) != bool(beat["speaker"]):
                problems.append(f"{where}: заполни и speaker, и line, или ни одного")
            if not beat["what"].strip():
                problems.append(f"{where}: пустое событие")
            if len(words(beat["line"])) > MAX_WORDS:
                problems.append(
                    f"{where}: реплика длиннее {MAX_WORDS} слов, раздели её на "
                    "несколько событий"
                )
            if given and beat["line"] and squash(beat["line"]) not in squash(source):
                problems.append(
                    f"{where}: реплики «{beat['line']}» нет в замысле. Убери её или "
                    "верни точные слова"
                )
            spoken.append(squash(beat["line"]))
        scene["cast"] = list(dict.fromkeys(scene["cast"]))
        seen["character"].update(scene["cast"])
    for kind, (label, _) in groups.items():
        if strangers := seen[kind] - ids[kind]:
            problems.append(f"{label}: в сценах неизвестные id {sorted(strangers)}")
        if idle := ids[kind] - seen[kind]:
            problems.append(f"{label}: не появляются ни в одной сцене {sorted(idle)}")
    # A line may be split between beats, so compare against the whole speech.
    speech = "".join(spoken)
    position = 0
    for line in given:
        found = speech.find(squash(line), position)
        if found >= 0:
            position = found + len(squash(line))
        elif squash(line) in speech:
            problems.append(f"Реплика «{line}» стоит не на своём месте по порядку")
        else:
            problems.append(f"Пропущена или изменена реплика «{line}»")
    if problems:
        raise Rejected("; ".join(problems))


def set_times(story, duration=None):
    """Time every beat. Return how many seconds are missing, negative if over."""
    beats = [b for s in story["scenes"] for b in s["beats"]]
    for beat in beats:
        if beat["line"]:
            low = speech_seconds(beat["line"])
            beat["limits"] = low, min(low + 2, MAX_SCENE)
            beat["seconds"] = low
        else:
            beat["limits"] = MIN_BEAT, MAX_SILENT
            beat["seconds"] = max(MIN_BEAT, min(beat["seconds"], 5))
    if not duration:
        return 0
    gap = duration - sum(b["seconds"] for b in beats)
    while gap:
        step = 1 if gap > 0 else -1
        room = [b for b in beats if b["seconds"] != b["limits"][step > 0]]
        if not room:
            break
        # Silent beats absorb the change before speech does.
        pick = min(room, key=lambda b: (bool(b["line"]), step * b["seconds"]))
        pick["seconds"] += step
        gap -= step
    if 0 < gap <= len(beats):
        # One extra second per beat is cheaper than rewriting the story.
        for beat in sorted(beats, key=lambda b: b["seconds"])[:gap]:
            beat["seconds"] += 1
        gap = 0
    return gap


def split_scenes(story):
    """Cut scenes longer than one generated clip at beat boundaries."""
    result = []
    for scene in story["scenes"]:
        total = sum(b["seconds"] for b in scene["beats"])
        parts = math.ceil(total / MAX_SCENE)
        for limit in range(math.ceil(total / parts), MAX_SCENE + 1):
            chunks = [[]]
            for beat in scene["beats"]:
                if chunks[-1] and (
                    sum(b["seconds"] for b in chunks[-1]) + beat["seconds"] > limit
                ):
                    chunks.append([])
                chunks[-1].append(beat)
            if len(chunks) <= parts:
                break
        result += [dict(scene, beats=chunk) for chunk in chunks]
    story["scenes"] = result


def outline_text(story):
    names = {c["id"]: c["name"] for c in story["characters"]}
    lines = [story["title"], ""]
    clock = 0
    for number, scene in enumerate(story["scenes"], 1):
        length = sum(b["seconds"] for b in scene["beats"])
        lines.append(
            f"Сцена {number}. {scene['place']}, {clock}–{clock + length} с. "
            f"В кадре: {', '.join(names[c] for c in scene['cast']) or 'никого'}"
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
        if len(words(event["line"])) > MAX_WORDS:
            problems.append(
                f"Событие {number}: реплика длиннее {MAX_WORDS} слов, раздели её"
            )
    speech = "".join(squash(e["line"]) for e in events)
    position = 0
    for line in quotes(source):
        found = speech.find(squash(line), position)
        if found < 0:
            problems.append(f"Нет дословно или не по порядку: «{line}»")
        else:
            position = found + len(squash(line))
    if duration:
        silent = sum(not e["line"] for e in events)
        spoken = sum(speech_seconds(e["line"]) for e in events)
        low = spoken + silent * MIN_BEAT
        high = spoken + 2 * (len(events) - silent) + silent * MAX_SILENT
        if low > duration:
            problems.append(
                f"Сценарий займёт не меньше {low} с, а ролик {duration} с. Сократи "
                "или объедини события, реплики пользователя сохрани"
            )
        elif high < duration:
            problems.append(
                f"Событий хватит только на {high} с из {duration}. Добавь около "
                f"{math.ceil((duration - high) / 5)} простых событий по смыслу"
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


def continues(story, number):
    """Whether a scene can start from the last frame of the one before it."""
    if not number:
        return False
    before, scene = story["scenes"][number - 1 : number + 1]
    return (
        before["place"] == scene["place"]
        and set(before["cast"]) == set(scene["cast"])
        and set(scene["props"]) <= set(before["props"])
    )


def scene_request(story, number, states, previous):
    """Describe one scene. The shared story comes first to reuse the prompt cache."""
    scene = story["scenes"][number]
    people = "\n".join(
        f"- {c['id']} ({c['name']}): {c['appearance']}" for c in story["characters"]
    )
    places = "\n".join(
        f"- {p['id']}: {p['description']}. {p['lighting']}" for p in story["places"]
    )
    beats = "\n".join(
        f"{i}. {b['seconds']} с. {b['what']}"
        + (f" Говорит {b['speaker']}: «{b['line']}»" if b["line"] else "")
        for i, b in enumerate(scene["beats"], 1)
    )
    props = "\n".join(f"- {k}: {states[k]}" for k in scene["props"]) or "нет"
    before = (
        f"Предыдущая сцена закончилась так: {previous['ending_composition']}\n"
        f"Её камера: {previous['camera']}"
        if previous
        else "Это первая сцена."
    )
    if continues(story, number):
        before += (
            "\nСъёмка продолжается без склейки с этого самого кадра. Повтори его в "
            "opening_composition и оставь ту же камеру."
        )
    return (
        f"ЗАМЫСЕЛ\n{story['source']}\n\nГЕРОИ\n{people}\n\nМЕСТА\n{places}\n\n"
        f"ИСТОРИЯ\n{outline_text(story)}\n"
        f"СНИМАЙ СЦЕНУ {number + 1} из {len(story['scenes'])}\n"
        f"Место: {scene['place']}\nВ кадре: {', '.join(scene['cast']) or 'никого'}\n"
        f"Предметы сейчас:\n{props}\n{before}\n"
        f"События, ровно по одному элементу actions на каждое:\n{beats}"
    )


def check_shots(shot, scene, states):
    problems = []
    if len(shot["actions"]) != len(scene["beats"]):
        raise Rejected(
            f"Нужно ровно {len(scene['beats'])} actions, получено "
            f"{len(shot['actions'])}"
        )
    texts = {
        k: shot[k] for k in ("opening_composition", "camera", "ending_composition")
    }
    for i, (action, beat) in enumerate(
        zip(shot["actions"], scene["beats"], strict=True), 1
    ):
        texts[f"action {i}"] = action["action"]
        line = squash(beat["line"])
        if line and line in squash(action["action"]):
            problems.append(f"action {i}: убери слова реплики")
        for change in action["changes"]:
            if change["prop"] not in states:
                problems.append(
                    f"action {i}: неизвестный предмет {change['prop']}. "
                    f"Есть только {sorted(states)}, иначе оставь changes пустым"
                )
            texts[f"action {i} changes"] = change["to"]
    for name, text in texts.items():
        if not text.strip():
            problems.append(f"{name}: пусто")
        elif re.search("[а-яё]", text, re.I):
            problems.append(f"{name}: пиши на английском")
    if problems:
        raise Rejected("; ".join(problems))


def hush(cast, speaker):
    """Say who stays silent in every beat: H3 invents speech for idle characters."""
    quiet = [c for c in cast if c != speaker]
    if not quiet:
        return ""
    if speaker:
        return f" {' and '.join(quiet)} silent with closed lips."
    return " Nobody speaks. All lips stay closed. Only quiet room sound."


def build(story, shot_list, pictures, folder, aspect, seed, mute=False):
    """Assemble the scenario. The model never touches this structure."""
    files = {p["alias"]: p for p in pictures}
    assets = {}
    references = {}
    for kind, items in (
        ("character", story["characters"]),
        ("environment", story["places"]),
        ("prop", story["props"]),
    ):
        for item in items:
            if item["picture"]:
                key = f"{kind}_{item['id']}"
                assets[key] = relative(files[item["picture"]]["path"], folder)
                name = item.get("name") or item["id"]
                references[kind, item["id"]] = dict(
                    asset=key, role=kind, description=f"{name}. {IGNORE[kind]}"
                )
    characters = {}
    for item in story["characters"]:
        characters[item["id"]] = dict(appearance=item["appearance"])
        if ref := references.get(("character", item["id"])):
            characters[item["id"]]["reference_assets"] = [ref["asset"]]
    places = {p["id"]: p for p in story["places"]}
    looks = {p["id"]: p["description"] for p in story["props"]}
    states = {p["id"]: p["start"] for p in story["props"]}
    scenes = []
    for number, (scene, shot) in enumerate(
        zip(story["scenes"], shot_list, strict=True), 1
    ):
        cast = scene["cast"]
        changed = [c["prop"] for a in shot["actions"] for c in a["changes"]]
        props = list(dict.fromkeys(scene["props"] + changed))
        wanted = (
            [("character", c) for c in cast]
            + [("environment", scene["place"])]
            + [("prop", p) for p in props]
        )
        initial = {p: states[p] for p in props}
        actions = []
        dialogue = []
        for i, (beat, action) in enumerate(
            zip(scene["beats"], shot["actions"], strict=True), 1
        ):
            people = dict.fromkeys([*beat["actors"], *filter(None, [beat["speaker"]])])
            entry = dict(
                id=f"a{i}",
                duration_seconds=beat["seconds"],
                actors=list(people),
                action=action["action"].strip() + hush(cast, beat["speaker"]),
            )
            if emotion := action["emotion"].strip():
                entry["emotion"] = emotion
            transitions = {}
            for change in action["changes"]:
                key = change["prop"]
                if change["to"] != states[key]:
                    transitions[key] = {"from": states[key], "to": change["to"]}
            for key, change in transitions.items():
                states[key] = change["to"]
            if transitions:
                entry["transitions"] = transitions
            actions.append(entry)
            if beat["line"]:
                line = dict(
                    action_id=entry["id"],
                    speaker=beat["speaker"],
                    language=story["language"],
                    text=beat["line"],
                )
                if emotion:
                    line["emotion"] = emotion
                dialogue.append(line)
        speakers = sorted({d["speaker"] for d in dialogue})
        place = places[scene["place"]]
        scenes.append(
            dict(
                id=f"scene_{number:02}",
                duration_seconds=sum(b["seconds"] for b in scene["beats"]),
                cast=cast,
                references=[references[k] for k in wanted if k in references],
                starting_frame=dict(strategy="generated"),
                **(dict(previous_frame=True) if continues(story, number - 1) else {}),
                opening_composition=shot["opening_composition"],
                environment=place["description"],
                visual_style=story["visual_style"],
                camera=shot["camera"],
                lighting=place["lighting"],
                props=initial,
                actions=actions,
                dialogue=dialogue,
                constraints=[
                    f"Exactly {len(cast)} characters in the scene: {', '.join(cast)}"
                    if cast
                    else "No people in the scene",
                    f"Only {' and '.join(speakers)} speak" if speakers else "No speech",
                    "Clothes, faces and the location stay unchanged",
                    *(f"{p}: {looks[p]}" for p in props),
                ],
                negative_instructions=NEGATIVE
                + ([] if speakers else ["speech", "voices", "talking", "narration"]),
                **(
                    dict(finish=dict(mix=dict(native=0)))
                    if mute and not speakers
                    else {}
                ),
                ending_composition=shot["ending_composition"],
            )
        )
    width, height = SIZES[aspect]
    return dict(
        version=4,
        title=story["title"],
        duration_seconds=sum(s["duration_seconds"] for s in scenes),
        **(dict(assets=assets) if assets else {}),
        characters=characters,
        generation=dict(width=width, height=height, aspect_ratio=aspect, seed=seed),
        scenes=scenes,
    )


def validate(doc, target):
    draft = target.with_name(f"{target.stem}.{uuid.uuid4().hex[:8]}.tmp.json")
    try:
        write(draft, doc)
        plan(draft)
    finally:
        draft.unlink(missing_ok=True)


def fits(value, schema):
    """Minimal structural check, in case the server ignores the format."""
    kind = schema["type"]
    if kind == "object":
        return isinstance(value, dict) and all(
            k in value and fits(value[k], s) for k, s in schema["properties"].items()
        )
    if kind == "array":
        return (
            isinstance(value, list)
            and len(value) >= min(1, schema.get("minItems", 0))
            and all(fits(v, schema["items"]) for v in value)
        )
    return isinstance(value, {"string": str, "integer": int, "boolean": bool}[kind])


class Writer:
    """One conversation setup shared by the story and scene stages."""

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
                    seed=self.seed + self.count,
                ),
            ),
        )
        return reply["message"]["content"], reply.get("done_reason") == "length"

    def refine(self, base, schema, limit, accept):
        """Ask until accept(value, draft, last) returns, feeding problems back."""
        messages = base
        for attempt in range(1, self.attempts + 1):
            text, cut = self.ask(messages, schema, limit)
            draft = dict(role="assistant", content=text)
            try:
                if cut:
                    raise Rejected("Ответ оборван. Пиши короче")
                value = parse(text)
                if not fits(value, schema):
                    raise Rejected("Ответ не соответствует схеме JSON")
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
    seed = random.randrange(1, 2**31) if seed is None else seed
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
    mute=False,
    log=lambda text: None,
):
    """Return the scenario and a readable outline of its story."""
    for i, item in enumerate(pictures, 1):
        item["alias"] = f"image_{i}.png"
    if len(pictures) > 9:
        raise ValueError("At most nine pictures are supported")
    given = quotes(source)
    if any(not squash(line) for line in given):
        raise ValueError("В сюжете остались пустые реплики «...». Впишите текст")
    needed = sum(speech_seconds(line) for line in given)
    if duration and needed > duration:
        raise ValueError(
            f"Реплики займут около {needed} с, а ролик {duration} с. "
            "Сократите текст или увеличьте --duration"
        )
    seed = random.randrange(1, 2**31) if seed is None else seed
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
        if gap and not (last and abs(gap) <= duration * 0.25):
            silent = max(1, math.ceil(abs(gap) / 5))
            raise Rejected(
                f"История короче ролика на {gap} с. Добавь около {silent} событий без "
                "речи: взгляды, жесты, реакции, действия с предметами"
                if gap > 0
                else f"История длиннее ролика на {-gap} с. Убери или объедини около "
                f"{silent} событий без речи"
            )
        if gap:
            log(f"  длина отличается от заданной на {-gap} с")
        accepted = story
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
                return story
            if missing:
                raise Rejected(f"История не передаёт замысел. {missing}")
        return story

    try:
        log("Пишу историю")
        try:
            story = writer.refine(base, STORY, limit, accept_story)
        except ValueError:
            if not accepted:
                raise
            log("  беру последний верный вариант, проверьте его сами")
            story = accepted
        split_scenes(story)
        story["source"] = source.strip()
        states = {p["id"]: p["start"] for p in story["props"]}
        rules = (DATA / SCENE_RULES).read_text(encoding="utf8")
        shot_list = []
        for number, scene in enumerate(story["scenes"]):
            log(f"Сцена {number + 1} из {len(story['scenes'])}")

            def accept_shots(shot, draft, last, scene=scene):
                check_shots(shot, scene, states)
                return shot

            request = scene_request(
                story, number, states, shot_list[-1] if shot_list else None
            )
            shot = writer.refine(
                [
                    dict(role="system", content=rules),
                    dict(role="user", content=request),
                ],
                shots(len(scene["beats"])),
                2500,
                accept_shots,
            )
            if continues(story, number):
                shot["opening_composition"] = shot_list[-1]["ending_composition"]
                shot["camera"] = shot_list[-1]["camera"]
            for action in shot["actions"]:
                for change in action["changes"]:
                    states[change["prop"]] = change["to"]
            shot_list.append(shot)
    finally:
        unload(endpoint, model, log)
    doc = build(story, shot_list, pictures, target.parent, aspect, seed, mute)
    validate(doc, target)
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


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf8")
    parser = argparse.ArgumentParser(
        prog="scenario-writer",
        description="Write a validated video scenario from a plot and pictures.",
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
        "--mute-silent",
        action="store_true",
        help="drop all sound in scenes without dialogue",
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
        if args.duration is not None and not 5 <= args.duration <= 600:
            raise ValueError("Choose a duration from 5 to 600 seconds")
        if args.attempts < 1 or (args.seed is not None and args.seed < 0):
            raise ValueError("Attempts must be positive and seed nonnegative")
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
            if path.exists() and not args.force:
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
            target.write_text(text, encoding="utf8")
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
            mute=args.mute_silent,
            log=log,
        )
        write(target, doc)
        outline_path.write_text(outline, encoding="utf8")
        print(
            json.dumps(
                dict(
                    written=str(target),
                    title=doc["title"],
                    scenes=len(doc["scenes"]),
                    duration_seconds=doc["duration_seconds"],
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
