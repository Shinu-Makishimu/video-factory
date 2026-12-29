"""Load an authored direction and resolve its cast, files and timing."""

import re
from pathlib import Path

from video_factory.configuration import check
from video_factory.storage import read

FPS = 24
RATE = 48000
GROUPS = ("cast", "places", "props", "setups")
FILES = ("picture", "clothing", "voice_sample", "file", "font")
SIZES = {"16:9": (1024, 576), "9:16": (576, 1024), "1:1": (768, 768)}
WORDS_PER_SECOND = 2.3
FASTEST = 3.6
LONGEST = 15
MAX_DURATION = 600
# Of 81 filmed takes with lines, 21 of 24 under 7 s had invented words, 22 of 57 longer ones.
CHATTY = 7
PACE = 2.6
AVOID = ["extra limbs", "duplicate characters", "cuts", "morphing"]
# Whoever is drawn into a set shapes every character placed there later.
EMPTY = [{"ask": "How many people or characters are in the picture?", "is": 0}]
MATCH = "match identity, shape, colours and clothing, ignore the picture background and pose"


def words(text):
    return len(re.findall(r"\w+(?:['’-]\w+)*", text))


def seconds(beat):
    if "seconds" in beat:
        return beat["seconds"]
    if "say" in beat:
        return max(2, round(words(beat["say"]["text"]) / WORDS_PER_SECOND * 2) / 2 + 1)
    return 3


def chatty(word_count, duration):
    """Flag a short take with more silence than speech."""
    return duration < CHATTY and 0 < word_count / PACE < duration / 2


def pictures(entry):
    value = entry.get("picture", [])
    return [value] if isinstance(value, str) else value


def person(doc, shot, name):
    """Return the scenario name and the entry for the look worn in this shot."""
    base = doc["cast"][name]
    look = shot.get("wear", {}).get(name)
    if not look:
        return name, base
    return f"{name}_{look}", {**base, **base["looks"][look]}


def sources(doc, name):
    """List the setup and those its set is made from, the first to draw first."""
    chain = [name]
    while True:
        setup = doc["setups"].get(chain[0], {})
        source = setup.get("relight") or setup.get("crop", {}).get("of")
        if not source:
            return chain
        if source in chain:
            raise ValueError(f"setup {name}: its set is made from itself")
        chain.insert(0, source)


def visible(doc, names):
    return [n for n in names if not doc["cast"][n].get("unseen")]


def portraits(doc, shots):
    """Order one picture for every used character or look that has none."""
    result = {}
    alone = [{"ask": "How many characters are in the picture?", "is": 1}]
    tail = (
        "Full body from head to feet, standing relaxed, facing the camera, neutral "
        f"face, plain light grey studio background. Style: {doc['style']}. No text."
    )
    for shot in shots:
        for name in visible(doc, shot["cast"]):
            entry = doc["cast"][name]
            if "picture" not in entry:
                result.setdefault(
                    name,
                    dict(
                        refs=[],
                        base=None,
                        prompt=f"One single character, alone. {entry['look']}. {tail}",
                        check=alone,
                    ),
                )
            look = shot["shot"].get("wear", {}).get(name)
            if look and not {"picture", "match"} & entry["looks"][look].keys():
                drawn = "picture" not in entry
                clothing = entry["looks"][look].get("clothing")
                dressed = (
                    "Dress the character in exactly the clothing from Reference 2: copy "
                    "its cut, colours, pattern and details. Take nothing else from "
                    "Reference 2, neither a face, hair, pose, text nor background. "
                    if clothing
                    else ""
                )
                result.setdefault(
                    f"{name}.{look}",
                    dict(
                        refs=[
                            *([] if drawn else pictures(entry)[:1]),
                            *([clothing] if clothing else []),
                        ],
                        base=name if drawn else None,
                        prompt="The same character as in Reference 1, same face and "
                        f"build. {dressed}New look: "
                        f"{person(doc, shot['shot'], name)[1]['look']}. {tail}",
                        check=alone,
                        whole=True,
                    ),
                )
    return result


def cast_pictures(doc, drawn):
    """Return the direction with the drawn portraits as character pictures."""
    cast = {k: dict(v) for k, v in doc["cast"].items()}
    for key, file in drawn.items():
        name, _, look = key.partition(".")
        if look:
            looks = dict(cast[name]["looks"])
            looks[look] = dict(looks[look], picture=str(file))
            cast[name]["looks"] = looks
        else:
            cast[name]["picture"] = str(file)
    return dict(doc, cast=cast)


def anchored(value, folder):
    """Make every authored file path absolute, relative to the file that names it."""
    if isinstance(value, list):
        return [anchored(v, folder) for v in value]
    if not isinstance(value, dict):
        return value
    result = {}
    for key, item in value.items():
        if key in FILES and isinstance(item, str):
            item = str((folder / item).resolve())
        elif key in FILES and isinstance(item, list):
            item = [str((folder / v).resolve()) for v in item if isinstance(v, str)]
        result[key] = anchored(item, folder)
    return result


def load(path, document=None):
    path = Path(path).resolve()
    doc = anchored(read(path) if document is None else document, path.parent)
    if not isinstance(doc, dict):
        raise ValueError("Expected a JSON object")
    if "library" in doc:
        source = (path.parent / doc.pop("library")).resolve()
        shared = anchored(read(source), source.parent)
        if {"library", "shots", "title"} & shared.keys():
            raise ValueError("A library holds shared entries, not shots")
        for group in GROUPS:
            if group in shared or group in doc:
                doc[group] = {**shared.get(group, {}), **doc.get(group, {})}
        doc = {**shared, **doc}
    check(doc, 1, "direction")
    for group in GROUPS:
        doc.setdefault(group, {})
    missing = [f for f in files(doc) if not Path(f).is_file()]
    if missing:
        for shot in doc["shots"]:
            for effect in shot.get("effects", []):
                if effect["file"] in missing:
                    raise ValueError(
                        f"shot {shot['id']}: missing effect file {effect['file']}"
                    )
        raise ValueError("Missing files " + ", ".join(missing))
    return doc


def files(value):
    if isinstance(value, list):
        for item in value:
            yield from files(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            if key in FILES:
                yield from [item] if isinstance(item, str) else item
            else:
                yield from files(item)
