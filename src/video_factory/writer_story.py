"""Validate the story and divide its events into takes."""

import re
import unicodedata
from collections import Counter

from .director.document import FILES, FPS, LONGEST, chatty, seconds, words
from .providers.h3 import padded_length
from .storage import DATA, read

FIELDS = read(DATA / "schemas/direction.v1.schema.json")["properties"]
MAX_SEED = FIELDS["seed"]["maximum"]
ID = FIELDS["cast"]["propertyNames"]["pattern"]
MIN_BEAT = seconds({})
TARGET_MIN, TARGET_MAX = 5, 8
# Reserve the continuation frame before rounding to a provider window.
MAX_TAKE = next(
    half / 2
    for half in range(2 * LONGEST, 0, -1)
    if padded_length(round(half / 2 * FPS) + 1) <= LONGEST * FPS
)


# One fixed light per scene: a change of light is a new scene.
SHIFT = re.compile(
    r"\b(transition(s|ing)?|(chang|turn)(es|s|ing) (from|(in)?to)|becom(es|ing)|fades|"
    r"fading (in)?to|then|later)\b",
    re.I,
)
PASSAGE = re.compile(
    r"(?:^|[.!?;])\W*((the|an?|one|some|two|three|several|many) )?"
    r"(time|night|day|hours?|days|weeks?|months?|years?) (passes|pass|goes by|go by)\b|"
    r"(?:^|[.!?;])\W*(проходит|проходят|прошл[аои]|прошёл|прошел|наступает|наступила?о?) "
    r"(\w+ )?(ночь|день|дня|дней|утро|вечер|время|час|часа|часов|недел[яию]|недель|"
    r"месяц|месяца|год|года|лет)\b",
    re.I,
)


# These belong to the walls. The set has to show them.
FIXED = re.compile(
    r"\b(door|gate|window|shutter|curtain|blind|drawer|cupboard|lamp|light|switch)s?$",
    re.I,
)
SMALL = {"a", "an", "the", "in", "on", "at", "of", "with", "and", "is"}


class Rejected(ValueError):
    """A problem the model can correct."""


def record(**fields):
    return {
        "type": "object",
        "properties": fields,
        "required": list(fields),
        "additionalProperties": False,
    }


def array(items, **limits):
    return {"type": "array", "items": items, **limits}


TEXT = {"type": "string"}
BOOL = {"type": "boolean"}
STORY = record(
    title=TEXT,
    language=TEXT,
    style=TEXT,
    sound=TEXT,
    characters=array(
        record(
            id=TEXT,
            name=TEXT,
            noun=TEXT,
            look=TEXT,
            voice=TEXT,
            unseen=BOOL,
            outfits=array(record(id=TEXT, look=TEXT)),
            picture=TEXT,
        )
    ),
    places=array(record(id=TEXT, look=TEXT, light=TEXT, picture=TEXT)),
    props=array(record(id=TEXT, look=TEXT, noun=TEXT, starts=TEXT, picture=TEXT)),
    scenes=array(
        record(
            place=TEXT,
            time_passed=BOOL,
            light=TEXT,
            meanwhile=array(record(prop=TEXT, to=TEXT)),
            present=array(TEXT),
            wear=array(record(who=TEXT, outfit=TEXT)),
            props=array(TEXT),
            beats=array(
                record(
                    what=TEXT,
                    actors=array(TEXT),
                    speaker=TEXT,
                    line=TEXT,
                    seconds={"type": "number"},
                    enters=array(TEXT),
                    leaves=array(TEXT),
                    changes=array(record(prop=TEXT, to=TEXT)),
                ),
                minItems=1,
            ),
        ),
        minItems=1,
    ),
)


def meaning(text):
    return set(re.findall(r"\w+", text.lower())) - SMALL


def changing_props(story, problems):
    """Neither the look of a prop nor its place may repeat a state that will change."""
    later = {
        change["prop"]
        for scene in story["scenes"]
        for change in [
            *scene["meanwhile"],
            *(c for beat in scene["beats"] for c in beat["changes"]),
        ]
    }
    for item in story["props"]:
        if item["id"] not in later:
            continue
        noun = item["noun"].strip()
        state = meaning(item["starts"]) - meaning(noun)
        if state and state <= meaning(item["look"]):
            problems.append(
                f"props.{item['id']}.look: предмет изменится, убери из look его "
                f"начальное состояние ({', '.join(sorted(state))}), оно уже в starts"
            )
        if not noun or FIXED.search(noun):
            continue
        for place in story["places"]:
            if not place["picture"].strip() and re.search(
                rf"\b{re.escape(noun)}s?\b", place["look"], re.I
            ):
                problems.append(
                    f"places.{place['id']}.look: убери «{noun}», этот предмет "
                    "меняется и уже есть в props"
                )


def english(problems, label, value):
    """Only the alphabet is checked, so names like café are fine."""
    letters = [c for c in value if c.isalpha()]
    if not letters or any(
        not unicodedata.name(c, "").startswith("LATIN") for c in letters
    ):
        problems.append(f"{label}: требуется описание на английском")


def cyrillic(text):
    """Tell the language of the narration. Quoted lines may be in another one."""
    return re.search("[а-яё]", re.sub(r'«[^»]*»|"[^"]*"|“[^”]*”', "", text), re.I)


def quotes(source):
    found = re.findall(r'[:—–-]\s*(?:«([^»]+)»|"([^"]+)"|“([^”]+)”)', source)
    return [text.strip() for match in found for text in match if text]


def speech_seconds(line):
    return seconds({"say": {"text": line}}) if line else 0


def bounds(line):
    if not line:
        return MIN_BEAT, TARGET_MAX
    low = speech_seconds(line)
    return low, min(low + 2, MAX_TAKE)


def check_lines(problems, source, lines):
    given = quotes(source)
    if not given:
        return
    # A long quote can span beats. Two quotes cannot become one line.
    pending = iter(given)
    expected = next(pending)
    for line in filter(None, lines):
        if expected == line:
            expected = next(pending, "")
        elif expected.startswith(line + " "):
            expected = expected[len(line) + 1 :]
        else:
            break
    else:
        if not expected:
            return
    problems.append(
        "Верни только дословные реплики в исходном порядке: " + " | ".join(given)
    )


def people(beat):
    return list(
        dict.fromkeys(
            [
                *beat["actors"],
                *beat["enters"],
                *beat["leaves"],
                *([beat["speaker"]] if beat["speaker"] else []),
            ]
        )
    )


def changes(beat, key="changes"):
    return {item["prop"]: item["to"].strip() for item in beat[key]}


def advance(present, beat):
    return (present | set(beat["enters"])) - set(beat["leaves"])


def waiting(scene):
    """Whoever enters first and did nothing before was not there at the opening."""
    met = set()
    late = set()
    for beat in scene["beats"]:
        late |= set(beat["enters"]) - met
        met |= set(people(beat))
    return late


def check_story(story, pictures, source):
    problems = []
    if not story["title"].strip():
        problems.append("Пустой title")
    for key in ("language", "style", "sound"):
        english(problems, key, story[key])
    sound = re.sub(r"\b(?:no|without) music\b", "", story["sound"], flags=re.I)
    if re.search(r"\b(music|soundtrack|melody|song|score|musical)\b", sound, re.I):
        problems.append("sound: только звуки места без музыки")

    def unique(label, names):
        if len(set(names)) != len(names):
            problems.append(f"{label}: повторяются id")

    def identifiers(label, items):
        names = [i["id"] for i in items]
        unique(label, names)
        for name in names:
            if not re.fullmatch(ID, name) or name in FILES:
                problems.append(f"{label}: неверный id «{name}»")

    kinds = {p["alias"]: p["kind"] for p in pictures}
    used = Counter()
    groups = {"characters": "character", "places": "environment", "props": "prop"}
    for group, kind in groups.items():
        identifiers(group, story[group])
        for item in story[group]:
            label = f"{group}.{item['id']}"
            alias = item["picture"] = item["picture"].strip()
            if alias:
                if kinds.get(alias) != kind:
                    problems.append(f"{label}: картинка {alias} не подходит")
                else:
                    used[alias] += 1
            for key in ("look", "voice", "light", "noun", "starts"):
                if key in item and (key != "voice" or item[key]):
                    english(problems, f"{label}.{key}", item[key])
    for alias in kinds:
        if used[alias] != 1:
            problems.append(f"Картинку {alias} используй ровно один раз")
    for place in story["places"]:
        if SHIFT.search(place["light"]):
            problems.append(
                f"places.{place['id']}.light: один постоянный свет. Другое время "
                "суток опиши в light новой сцены"
            )
    changing_props(story, problems)
    cast = {c["id"]: c for c in story["characters"]}
    unseen = {k for k, c in cast.items() if c["unseen"]}
    compiled_names = list(cast)
    for name, person in cast.items():
        if not person["name"].strip():
            problems.append(f"{name}: пустое имя")
        identifiers(name, person["outfits"])
        for outfit in person["outfits"]:
            english(problems, f"{name}.outfits.look", outfit["look"])
            compiled_names.append(f"{name}_{outfit['id']}")
        for look in [person["look"], *(o["look"] for o in person["outfits"])]:
            if re.search(
                r"\b(voice|speaks?|timbre|accent|whispers?|vocal)\b", look, re.I
            ):
                problems.append(f"{name}: перенеси голос из look в voice")
    unique("characters и outfits", compiled_names)

    states = {p["id"]: p["starts"].strip() for p in story["props"]}
    seen = {key: set() for key in groups}
    last = {}
    lines = []
    for number, scene in enumerate(story["scenes"], 1):
        label = f"Сцена {number}"
        place = scene["place"]
        seen["places"].add(place)
        seen["props"].update(scene["props"])
        unique(label + ".present", scene["present"])
        unique(label + ".props", scene["props"])
        if scene["light"].strip():
            english(problems, f"{label}.light", scene["light"])
            if SHIFT.search(scene["light"]):
                problems.append(f"{label}.light: один постоянный свет на сцену")
        elif scene["time_passed"] and place in last:
            problems.append(
                f"{label}: прошло время, опиши в light время суток, погоду и свет"
            )
        # Models often list newcomers as present too. The entrance is explicit, keep it.
        late = waiting(scene)
        scene["present"] = [p for p in scene["present"] if p not in late]
        present = set(scene["present"])
        here = present.copy()
        if (
            place in last
            and not scene["time_passed"]
            and (stayed := late & last[place])
        ):
            problems.append(
                f"{label}: {sorted(stayed)} входит, но раньше не уходил. Покажи уход "
                "событием с leaves в прошлой сцене"
            )
        elif place in last and not scene["time_passed"] and present != last[place]:
            problems.append(
                f"{label}: present должен быть {sorted(last[place])} или укажи "
                "time_passed. Уходы и возвращения из замысла не удаляй"
            )
        if scene["meanwhile"] and not scene["time_passed"]:
            problems.append(f"{label}: meanwhile только при time_passed=true")
        unique(label + ".meanwhile", [c["prop"] for c in scene["meanwhile"]])
        for prop, state in changes(scene, "meanwhile").items():
            english(problems, f"{label}.meanwhile.to", state)
            if prop not in scene["props"]:
                problems.append(f"{label}: {prop} отсутствует в props сцены")
            elif prop in states:
                states[prop] = state
        for n, beat in enumerate(scene["beats"], 1):
            at = f"{label}, событие {n}"
            for key in ("actors", "enters", "leaves"):
                unique(f"{at}.{key}", beat[key])
            if repeated := present.intersection(beat["enters"]):
                problems.append(f"{at}: уже в месте, повторный вход {sorted(repeated)}")
            here.update(people(beat))
            if absent := set(people(beat)) - present - set(beat["enters"]) - unseen:
                problems.append(
                    f"{at}: отсутствуют {sorted(absent)}, проверь present и enters"
                )
            present = advance(present, beat)
            speaker = beat["speaker"]
            line = beat["line"] = beat["line"].strip()
            lines.append(line)
            if not beat["what"].strip():
                problems.append(f"{at}: пустое what")
            elif cyrillic(source) and not cyrillic(beat["what"]):
                problems.append(f"{at}: what пиши по-русски")
            if PASSAGE.search(beat["what"]):
                problems.append(
                    f"{at}: ход времени не событие. Убери его и начни новую сцену с "
                    "time_passed=true и своим light"
                )
            if bool(line) != bool(speaker):
                problems.append(f"{at}: нужны и speaker, и line")
            if speaker in cast and not cast[speaker]["voice"].strip():
                problems.append(f"{at}: нужен voice для {speaker}")
            if speech_seconds(line) > MAX_TAKE:
                problems.append(f"{at}: раздели длинную реплику между событиями")
            unique(at + ".changes", [c["prop"] for c in beat["changes"]])
            for prop, state in changes(beat).items():
                english(problems, f"{at}.changes.to", state)
                if prop not in scene["props"]:
                    problems.append(f"{at}: {prop} отсутствует в props сцены")
                elif prop in states:
                    if states[prop].casefold() == state.casefold():
                        problems.append(f"{at}: {prop} уже в состоянии {state}")
                    states[prop] = state
        last[place] = present
        seen["characters"].update(here)
        unique(label + ".wear", [w["who"] for w in scene["wear"]])
        for wear in scene["wear"]:
            name = wear["who"]
            outfits = cast.get(name, {}).get("outfits", [])
            if name not in here - unseen or wear["outfit"] not in {
                o["id"] for o in outfits
            }:
                problems.append(f"{label}: неверный wear для {name}")
    for group, names in seen.items():
        known = {i["id"] for i in story[group]}
        if names - known:
            problems.append(f"{group}: неизвестные id {sorted(names - known)}")
        if known - names:
            problems.append(f"{group}: не используются {sorted(known - names)}")
    check_lines(problems, source, lines)
    if problems:
        raise Rejected("; ".join(problems))


def set_times(story, duration=None):
    beats = [b for s in story["scenes"] for b in s["beats"]]
    limits = []
    for beat in beats:
        low, high = bounds(beat["line"])
        if beat["line"]:
            beat["seconds"] = low
        else:
            beat["seconds"] = round(max(low, min(beat["seconds"], high)) * 2) / 2
        limits.append((low, high))
    if not duration:
        return 0
    gap = duration - sum(b["seconds"] for b in beats)
    # Each pass spends half a second of available slack.
    step = 0.5 if gap > 0 else -0.5
    for _ in range(int(abs(gap) * 2)):
        room = [b for b, limit in zip(beats, limits) if b["seconds"] != limit[step > 0]]
        if not room:
            break
        pick = min(room, key=lambda b: (bool(b["line"]), step * b["seconds"]))
        pick["seconds"] += step
        gap -= step
    return gap


def cut(beats, present=(), unseen=()):
    """Choose boundaries for the whole scene so a short last line can join back."""
    available = []
    here = set(present)
    unseen = set(unseen)
    for beat in beats:
        available.append(here - unseen)
        here = advance(here, beat)
    best = {len(beats): (0, 0, 0)}
    for i in reversed(range(len(beats))):
        length = changing = speech = 0
        options = []
        speakers = set()
        visible = available[i].copy()
        for j in range(i, len(beats)):
            beat = beats[j]
            changing += bool(beat["changes"])
            length += beat["seconds"]
            if changing > 1 or length > MAX_TAKE:
                break
            speech += words(beat["line"])
            visible.update(set(people(beat)) - unseen)
            if beat["speaker"]:
                speakers.add(beat["speaker"])
            if len(speakers) > len(visible) or j + 1 not in best:
                continue
            risk, cost, _ = best[j + 1]
            risk += chatty(speech, padded_length(round(length * FPS)) / FPS)
            distance = max(TARGET_MIN - length, length - TARGET_MAX, 0)
            options.append((risk, cost + distance**2 + 1, j + 1))
        if options:
            best[i] = min(options)
    if 0 not in best:
        raise Rejected(
            "Для каждого голоса нужен видимый герой в шоте. Проверь present и unseen"
        )
    start = 0
    for _ in beats:
        end = best[start][2]
        yield beats[start:end]
        if end == len(beats):
            break
        start = end
