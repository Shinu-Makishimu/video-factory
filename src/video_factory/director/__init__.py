"""Compile a short authored direction into keyframe orders and a v4 scenario."""

import re
import subprocess
from math import isfinite
from pathlib import Path

from video_factory.audio.master import decoded_length
from video_factory.configuration import check
from video_factory.providers.h3 import MAX_WINDOW, padded_length
from video_factory.storage import read

from .overlays import validate
from .props import shot_checks, species, subject_name

FPS = 24
RATE = 48000
GROUPS = ("cast", "places", "props", "setups")
FILES = ("picture", "clothing", "voice_sample", "file", "font")
SIZES = {"16:9": (1024, 576), "9:16": (576, 1024), "1:1": (768, 768)}
WORDS_PER_SECOND = 2.3
FASTEST = 3.6
LONGEST = 15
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


def load(path):
    path = Path(path).resolve()
    doc = anchored(read(path), path.parent)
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


def effect_offset(effect, beats, frames):
    """Count whole frames before the beat, then round only the authored offset."""
    for key in ("at", "gain_db", "fade_in", "fade_out", "pan"):
        if not isfinite(effect.get(key, 0)):
            raise ValueError(f"{key} must be finite")
    beat = int(effect.get("beat", 1))
    if not 1 <= beat <= len(beats):
        raise ValueError(f"unknown beat {beat}")
    before = sum(b["frames"] for b in beats[: beat - 1])
    offset = before * (RATE // FPS) + round(effect["at"] * RATE)
    if not 0 <= offset < frames * (RATE // FPS):
        raise ValueError("at is outside the shot")
    return offset


def review(doc):
    """Resolve every shot in story order. Collect all problems before any inference."""
    problems = []
    notes = []
    shots = []
    sounds = set()
    states = {k: p["starts"] for k, p in doc["props"].items()}
    seen = {}
    for name, setup in doc["setups"].items():
        for number, layer in enumerate(setup.get("overlays", []), 1):
            try:
                validate(layer)
            except ValueError as exc:
                problems.append(f"setup {name}: overlay {number}: {exc}")
        if setup["place"] not in doc["places"]:
            problems.append(f"setup {name}: unknown place {setup['place']}")
        elif crop := setup.get("crop"):
            at = f"setup {name}: crop "
            if max(crop["left"], crop["top"]) + crop["width"] > 1:
                problems.append(at + "leaves the picture")
            if "of" in crop:
                if "crop" in doc["setups"].get(crop["of"], {"crop": 1}):
                    problems.append(at + "needs a setup that is not a crop itself")
            elif not (
                setup.get("picture") or doc["places"][setup["place"]].get("picture")
            ):
                problems.append(at + "needs a picture or the name of a setup in of")
    for shot in doc["shots"]:
        name = shot["id"]
        where = f"shot {name}: "
        if name in seen:
            problems.append(where + "duplicate id")
        if shot["setup"] not in doc["setups"]:
            problems.append(where + f"unknown setup {shot['setup']}")
        cast = shot.get("cast", [])
        props = shot.get("props", [])
        for kind, used in (("cast", cast), ("props", props)):
            for unknown in sorted(set(used) - doc[kind].keys()):
                problems.append(where + f"{unknown} is not in {kind}")
        for who, look in shot.get("wear", {}).items():
            if who not in cast or look not in doc["cast"].get(who, {}).get("looks", {}):
                problems.append(where + f"{who} has no look {look} here")
        before = {k: states[k] for k in props if k in states}
        beats = []
        changes = 0
        for number, beat in enumerate(shot["beats"], 1):
            at = where + f"beat {number}: "
            length = seconds(beat)
            who = beat.get("who", [])
            if say := beat.get("say"):
                if say["who"] not in cast:
                    problems.append(at + f"speaker {say['who']} is not in the shot")
                if who and say["who"] not in who:
                    who = [*who, say["who"]]
                if words(say["text"]) / length > FASTEST:
                    problems.append(at + "too many words for its length")
                if say["text"] in beat["do"]:
                    problems.append(at + "keep the spoken text only in say")
            for unknown in sorted(set(who) - set(cast)):
                problems.append(at + f"{unknown} is not in the shot")
            transitions = {}
            for prop, state in beat.get("change", {}).items():
                changes += 1
                if prop not in props or prop not in states:
                    problems.append(at + f"{prop} is not a prop of this shot")
                elif states[prop] == state:
                    problems.append(at + f"{prop} is already: {state}")
                else:
                    transitions[prop] = {"from": states[prop], "to": state}
                    states[prop] = state
            beats.append(
                dict(beat, frames=round(length * FPS), who=who, transitions=transitions)
            )
        speakers = {b["say"]["who"] for b in shot["beats"] if "say" in b}
        if set(cast) <= doc["cast"].keys() and len(speakers) > len(visible(doc, cast)):
            problems.append(where + "every voice needs a visible character in the shot")
        start = shot.get("start")
        # The latest take from this camera, also when closer shots came between.
        earlier = next((s for s in shots[::-1] if s["setup"] == shot["setup"]), None)
        continued = None
        if start is None:
            if not earlier:
                problems.append(where + "describe start, this setup is new")
            elif "end" in earlier["shot"]:
                start = {"use": earlier["id"] + ".end"}
            else:
                continued = earlier["id"]
                notes.append(where + f"continues from the last frame of {continued}")
        elif earlier and not start.keys() & {"from", "picture", "cut"}:
            problems.append(
                where + f"a new start throws away where {earlier['id']} ended. Leave "
                "start out to go on from there, or set start.cut if time has passed"
            )
        for key in ("start", "end"):
            frame = shot.get(key) or {}
            for who in sorted(set(frame.get("cast", [])) - set(cast)):
                problems.append(where + f"{key}.cast: {who} is not in the shot")
            shown = [
                n
                for n in cast
                if re.search(rf"\b{re.escape(n)}\b", frame.get("show", ""), re.I)
            ]
            if "cast" not in frame and shown and len(shown) < len(cast):
                absent = ", ".join(n for n in cast if n not in shown)
                notes.append(
                    where + f"{key} does not name {absent} but gets the portrait. "
                    f"Set {key}.cast if somebody is not in the picture yet"
                )
            source = frame.get("from")
            if source and (
                source not in {f"{k}.{e}" for k, v in seen.items() for e in v}
                and not (key == "end" and source == name + ".start" and start)
                and source != f"set.{shot.get('setup')}"
            ):
                problems.append(
                    where + f"{key}.from names no earlier keyframe {source}"
                )
        total = sum(b["frames"] for b in beats)
        length = padded_length(total + bool(continued))
        if length > MAX_WINDOW:
            problems.append(where + f"{total / FPS:g} s exceeds one take, split it")
        # Whole provider windows keep the ending picture on the last visible frame.
        frames = length - bool(continued)
        beats[-1]["frames"] += frames - total
        effects = []
        for number, effect in enumerate(shot.get("effects", []), 1):
            label = where + f"effect {number}: "
            try:
                offset = effect_offset(effect, beats, frames)
            except ValueError as exc:
                problems.append(label + str(exc))
                continue
            file = effect["file"]
            if file not in sounds:
                try:
                    decoded_length(Path(file))
                except (ValueError, subprocess.CalledProcessError):
                    problems.append(
                        label + f"expected decodable mono or stereo audio in {file}"
                    )
                sounds.add(file)
            effects.append((offset, effect))
        if frames / FPS > LONGEST:
            notes.append(where + f"{frames / FPS:.1f} s, takes over 15 s drift more")
        spoken = sum(words(b["say"]["text"]) for b in beats if b.get("say")) / PACE
        if spoken and frames / FPS < CHATTY and spoken < frames / FPS / 2:
            notes.append(
                where + "a short line in a short take, the model likes to fill the "
                "silence with invented words. Join it with a neighbour"
            )
        if changes > 1 and "end" not in shot:
            notes.append(where + "several prop changes without an end picture")
        for item in shot.get("check", []):
            if not isinstance(item.get("at"), (str, type(None))) and (
                item["at"] >= frames / FPS
            ):
                problems.append(where + "check time is outside the shot")
        caption = shot.get("caption")
        if caption and caption.get("from", 0) >= frames / FPS:
            problems.append(where + "caption starts after the shot")
        item = dict(
            id=name,
            setup=shot["setup"],
            shot=shot,
            start=start,
            continued=continued,
            beats=beats,
            effects=effects,
            frames=frames,
            cast=cast,
            before=before,
            after={k: states[k] for k in before},
        )
        seen[name] = [k for k in ("start", "end") if shot.get(k)]
        shots.append(item)
    if sum(s["frames"] for s in shots) > 600 * FPS:
        problems.append("the film exceeds 600 seconds")
    if problems:
        raise ValueError("; ".join(problems))
    continued = {s["continued"] for s in shots if s["continued"]}
    for shot in shots:
        shot["checks"] = shot_checks(doc, shot, shot["id"] in continued, notes)
        if not shot["checks"]:
            notes.append(f"shot {shot['id']}: nothing to check, mistakes will pass")
    return shots, notes


def steady(doc, shots, shot):
    """Tell whether every earlier shot of this setup kept its camera and light."""
    same = [s for s in shots[: shots.index(shot)] if s["setup"] == shot["setup"]]
    return not any(
        "light" in s["shot"] or any(b.get("camera") for b in s["beats"]) for s in same
    )


def decorated(doc, name):
    setup = doc["setups"][name]
    parent = setup.get("crop", {}).get("of")
    return bool(setup.get("overlays") or doc["setups"].get(parent, {}).get("overlays"))


def orders(doc, shots):
    """List keyframes in dependency order. References come before the prompt text."""
    result = {}
    used = {}
    for shot in shots:
        # The set a crop is cut from has to be drawn first.
        source = doc["setups"][shot["setup"]].get("crop", {}).get("of")
        used.update(
            dict.fromkeys([source, shot["setup"]] if source else [shot["setup"]])
        )
    for name in used:
        setup = doc["setups"][name]
        place = doc["places"][setup["place"]]
        if crop := setup.get("crop"):
            source = (
                dict(base="set." + crop["of"])
                if "of" in crop
                else dict(picture=setup.get("picture") or place["picture"])
            )
            result["set." + name] = dict(source, crop=crop, check=[])
            continue
        if "picture" in setup:
            result["set." + name] = dict(picture=setup["picture"], check=[])
            continue
        refs = pictures(place)
        lead = (
            "Show the place from Reference 1 through the camera described here. Keep its objects, materials and colours. "
            if refs
            else ""
        )
        result["set." + name] = dict(
            refs=refs,
            base=None,
            prompt=f"{lead}An empty set with nobody in it. {place['look']}. Camera: {setup['camera']}. "
            f"Lighting: {setup.get('light', 'natural')}. Style: {doc['style']}. No text.",
            check=EMPTY,
        )
    for name in used:
        if layers := doc["setups"][name].get("overlays"):
            result["set." + name]["overlays"] = layers
    for shot in shots:
        identities = {}
        for actor in visible(doc, shot["cast"]):
            _, item = person(doc, shot["shot"], actor)
            if files := pictures(item):
                identities[actor] = dict(picture=files[0], match=item.get("match", ""))
        for key in ("start", "end"):
            frame = shot["shot"].get(key)
            if not frame:
                continue
            name = f"{shot['id']}.{key}"
            present = frame.get("cast", shot["cast"])
            known = {k: v for k, v in identities.items() if k in present}
            if "picture" in frame:
                result[name] = dict(
                    picture=frame["picture"],
                    check=frame.get("check", []),
                    identities=known,
                )
                continue
            default = "set." + shot["setup"]
            if key == "end" and shot["start"]:
                default = shot["start"].get("use", shot["id"] + ".start")
            base = frame.get("from", default)
            refs = []
            lines = []
            phrases = []
            for group, names in (
                ("cast", visible(doc, present)),
                ("props", shot["shot"].get("props", [])),
            ):
                for entry in names:
                    item = doc[group][entry]
                    if group == "cast":
                        item = person(doc, shot["shot"], entry)[1]
                        if noun := item.get("noun"):
                            phrases.append(noun)
                        else:
                            phrases.extend([species(item["look"]), "person", "animal"])
                    else:
                        label = entry.replace("_", " ")
                        phrases.append(
                            item.get("noun") or subject_name(item["look"], label)
                        )
                    numbers = []
                    for picture in pictures(item):
                        refs.append(picture)
                        numbers.append(f"Reference {len(refs) + 1}")
                    source = (
                        f", as in {' and '.join(numbers)}, {item.get('match', MATCH)}"
                        if numbers
                        else ""
                    )
                    lines.append(f"{entry}: {item['look']}{source}.")
            result[name] = dict(
                identities=known,
                phrases=list(dict.fromkeys(phrases)),
                refs=refs,
                base=base,
                prompt="Edit Reference 1. Keep its camera, framing, room or landscape, lighting and "
                "every object that is not mentioned exactly as they are. "
                f"New picture: {frame['show']}. "
                + " ".join(lines)
                + " Each character appears once. Same softness, contrast and grain as Reference 1. "
                + (
                    "Keep all existing artwork and lettering unchanged. No new text."
                    if decorated(doc, shot["setup"])
                    else "No text."
                ),
                check=frame.get("check", []),
            )
    return result


def scenario(doc, shots, keyframes, recordings=None):
    """Build the v4 document from verified keyframe files."""
    width, height = SIZES[doc.get("format", "16:9")]
    assets = {}
    characters = {}
    people = {}
    sounds = {}
    for shot in shots:
        for base in shot["cast"]:
            name, item = person(doc, shot["shot"], base)
            people[name] = item
            sounds[name] = (recordings or {}).get(base)
    for name, item in people.items():
        files = pictures(item)
        for i, file in enumerate(files):
            assets[f"cast-{name}-{i}"] = file
        look = item["look"] + (f". Voice: {item['voice']}" if "voice" in item else "")
        characters[name] = dict(
            appearance=look,
            **(
                {"reference_assets": [f"cast-{name}-{i}" for i in range(len(files))]}
                if files
                else {}
            ),
        )
        if sounds[name]:
            characters[name]["voice_reference"] = sounds[name]
    for name, item in doc["props"].items():
        if "picture" in item:
            assets["prop-" + name] = item["picture"]
    unused = {"set." + s["setup"] for s in shots}
    unused -= {"set." + s["setup"] for s in shots if s["continued"]}
    for name, file in keyframes.items():
        if name not in unused:
            assets["key-" + name.replace(".", "-")] = str(file)
    scenes = []
    for shot in shots:
        source = shot["shot"]
        setup = doc["setups"][shot["setup"]]
        names = {name: person(doc, source, name)[0] for name in shot["cast"]}
        cast = list(names.values())
        references = [
            dict(
                asset=f"cast-{name}-{i}",
                role="character",
                description=f"{name}, {people[name].get('match', MATCH)}",
            )
            for name in cast
            for i in range(len(pictures(people[name])))
        ] + [
            dict(
                asset="prop-" + name,
                role="prop",
                description=f"{name}, {doc['props'][name]['look']}",
            )
            for name in source.get("props", [])
            if "picture" in doc["props"][name]
        ]
        actions = []
        dialogue = []
        for number, beat in enumerate(shot["beats"], 1):
            action = dict(
                id=f"b{number}",
                duration_seconds=beat["frames"] / FPS,
                action=beat["do"],
            )
            for key, value in (
                ("actors", [names[n] for n in beat["who"]]),
                ("emotion", beat.get("feel")),
                ("steps", beat.get("steps")),
                ("camera", beat.get("camera")),
                ("transitions", beat["transitions"]),
            ):
                if value:
                    action[key] = value
            actions.append(action)
            if say := beat.get("say"):
                dialogue.append(
                    dict(
                        action_id=action["id"],
                        speaker=names[say["who"]],
                        language=doc.get("language", "English"),
                        text=say["text"],
                        emotion=say.get("tone", "natural"),
                    )
                )
        sound = ". ".join(filter(None, [doc.get("sound"), source.get("sound")]))
        moving = any(beat.get("camera") for beat in shot["beats"])
        changed = {k for beat in shot["beats"] for k in beat["transitions"]}
        keep = [
            "Same set and same clothing for the whole take"
            if moving
            else "Same set, same camera and same clothing for the whole take",
            "Everything not mentioned stays still and keeps its shape, number and place",
            "Characters in view: "
            + (", ".join(names[n] for n in visible(doc, shot["cast"])) or "none"),
            *(f"{k}: {doc['props'][k]['look']}" for k in source.get("props", [])),
            *source.get("keep", []),
        ]
        if changed:
            keep[0] += ", except for the scripted prop changes"
        if shot is not shots[-1]:
            # Naming an idle prop here tempts the model to use it. The check decides.
            keep.append("Perform only the listed actions")
        if not visible(doc, shot["cast"]):
            keep.append(
                "Nobody enters the picture and no hand reaches in, "
                "every change happens by itself"
            )
        scene = dict(
            id=shot["id"],
            duration_seconds=shot["frames"] / FPS,
            cast=cast,
            references=references,
            starting_frame={"strategy": "generated"},
            # Describing the whole place pulls a close shot away from its picture.
            environment="the shot opens exactly on <Picture 1> and stays in its set"
            + (
                ", which goes on unchanged where the camera turns"
                if moving
                else " and framing. Show nothing of the place beyond that picture"
            ),
            visual_style=doc["style"],
            camera="One unbroken take, the camera moves only as the timed actions say"
            if moving
            else setup["camera"],
            prompt_format="sections",
            props=shot["before"],
            actions=actions,
            speech_direction=not source.get("allow_unscripted", False),
            speech_check="allow_extra" if source.get("allow_unscripted") else "script",
            constraints=keep,
            negative_instructions=[
                "new on-screen text"
                if decorated(doc, shot["setup"])
                else "on-screen text",
                *AVOID,
                *doc.get("avoid", []),
            ],
        )
        if not moving and "light" not in source:
            scene["lasting"] = "review" if source.get("set_change") else "strict"
        if sound:
            scene["soundscape"] = sound
        if light := source.get("light", setup.get("light")):
            scene["lighting"] = light
        if shot["continued"]:
            scene["previous_frame"] = True
            scene["previous_scene"] = shot["continued"]
            if steady(doc, shots, shot):
                scene["background"] = f"key-set-{shot['setup']}"
            # The strategy is ignored for a continuation, the schema still needs one.
            scene["opening_composition"] = "Continue the previous shot"
        else:
            key = shot["start"].get("use", shot["id"] + ".start")
            scene["starting_frame"] = dict(
                strategy="provided", asset="key-" + key.replace(".", "-")
            )
        if "end" in source:
            scene["ending_frame"] = {"asset": f"key-{shot['id']}-end"}
        if dialogue:
            scene["dialogue"] = dialogue
        if "seed" in source:
            scene["generation"] = {"seed": source["seed"]}
        if shot["checks"]:
            scene["checks"] = shot["checks"]
        if caption := source.get("caption"):
            start = caption.get("from", 0)
            limit = shot["frames"] / FPS
            scene["finish"] = {
                "mix": {"native": 1},
                "output": {
                    "style": {"position": "bottom", "size": 34, "margin": 40},
                    "overlays": [
                        dict(
                            start=start,
                            end=min(limit, start + caption.get("seconds", limit)),
                            text=caption["text"],
                        )
                    ],
                },
            }
        scenes.append(scene)
    return dict(
        version=4,
        title=doc["title"],
        duration_seconds=sum(s["duration_seconds"] for s in scenes),
        assets=assets,
        characters=characters,
        generation=dict(
            width=width,
            height=height,
            aspect_ratio=doc.get("format", "16:9"),
            seed=doc["seed"],
            **{k: doc[k] for k in ("dialogue", "draft_limit") if k in doc},
        ),
        scenes=scenes,
    )
