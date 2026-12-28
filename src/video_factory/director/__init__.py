"""Compile a short authored direction into keyframe orders and a v4 scenario."""

import re
from pathlib import Path

from video_factory.configuration import check
from video_factory.providers.h3 import MAX_WINDOW, padded_length
from video_factory.storage import read

FPS = 24
SIZES = {"16:9": (1024, 576), "9:16": (576, 1024), "1:1": (768, 768)}
WORDS_PER_SECOND = 2.3
FASTEST = 3.6
LONGEST = 15
AVOID = ["on-screen text", "extra limbs", "duplicate characters", "cuts", "morphing"]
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


def load(path):
    path = Path(path).resolve()
    doc = read(path)
    check(doc, 1, "direction")
    for group in ("cast", "places", "props"):
        doc.setdefault(group, {})
    entries = [
        *doc["cast"].values(),
        *doc["places"].values(),
        *doc["props"].values(),
        *doc["setups"].values(),
        *(s[k] for s in doc["shots"] for k in ("start", "end") if k in s),
    ]
    for entry in entries:
        if "picture" in entry:
            files = [str((path.parent / p).resolve()) for p in pictures(entry)]
            for file in files:
                if not Path(file).is_file():
                    raise ValueError(f"Missing picture {file}")
            entry["picture"] = files if isinstance(entry["picture"], list) else files[0]
    if "file" in doc.get("music", {}):
        doc["music"]["file"] = str((path.parent / doc["music"]["file"]).resolve())
    return doc


def review(doc):
    """Resolve every shot in story order. Collect all problems before any inference."""
    problems = []
    notes = []
    shots = []
    states = {k: p["starts"] for k, p in doc["props"].items()}
    seen = {}
    previous = None
    for name, setup in doc["setups"].items():
        if setup["place"] not in doc["places"]:
            problems.append(f"setup {name}: unknown place {setup['place']}")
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
        start = shot.get("start")
        same = previous and previous["setup"] == shot["setup"]
        continued = False
        if start is None:
            if not same:
                problems.append(where + "describe start after a change of setup")
            elif "end" in previous["shot"]:
                start = {"use": previous["id"] + ".end"}
            else:
                continued = True
                notes.append(
                    where + f"continues from the last frame of {previous['id']}"
                )
        elif same and "from" not in start and "picture" not in start:
            notes.append(where + "new start in the same setup reads as a jump cut")
        for key in ("start", "end"):
            source = (shot.get(key) or {}).get("from")
            if source and (
                source not in {f"{k}.{e}" for k, v in seen.items() for e in v}
                and not (key == "end" and source == name + ".start" and start)
            ):
                problems.append(
                    where + f"{key}.from names no earlier keyframe {source}"
                )
        total = sum(b["frames"] for b in beats)
        length = padded_length(total + continued)
        if length > MAX_WINDOW:
            problems.append(where + f"{total / FPS:g} s exceeds one take, split it")
        # Whole provider windows keep the ending picture on the last visible frame.
        frames = length - continued
        beats[-1]["frames"] += frames - total
        if frames / FPS > LONGEST:
            notes.append(where + f"{frames / FPS:.1f} s, takes over 15 s drift more")
        if changes > 1 and "end" not in shot:
            notes.append(where + "several prop changes without an end picture")
        checks = [*(shot.get("end") or {}).get("check", []), *shot.get("check", [])]
        if not checks:
            notes.append(where + "nothing to check, mistakes will pass")
        for item in checks:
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
            frames=frames,
            cast=cast,
            before=before,
        )
        seen[name] = [k for k in ("start", "end") if shot.get(k)]
        shots.append(item)
        previous = item
    if sum(s["frames"] for s in shots) > 600 * FPS:
        problems.append("the film exceeds 600 seconds")
    if problems:
        raise ValueError("; ".join(problems))
    return shots, notes


def orders(doc, shots):
    """List keyframes in dependency order. References come before the prompt text."""
    result = {}
    used = dict.fromkeys(s["setup"] for s in shots)
    for name in used:
        setup = doc["setups"][name]
        place = doc["places"][setup["place"]]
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
            check=[],
        )
    for shot in shots:
        for key in ("start", "end"):
            frame = shot["shot"].get(key)
            if not frame:
                continue
            name = f"{shot['id']}.{key}"
            if "picture" in frame:
                result[name] = dict(
                    picture=frame["picture"], check=frame.get("check", [])
                )
                continue
            default = "set." + shot["setup"]
            if key == "end" and shot["start"]:
                default = shot["start"].get("use", shot["id"] + ".start")
            base = frame.get("from", default)
            refs = []
            lines = []
            for group, names in (
                ("cast", shot["cast"]),
                ("props", shot["shot"].get("props", [])),
            ):
                for entry in names:
                    item = doc[group][entry]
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
                refs=refs,
                base=base,
                prompt="Edit Reference 1. Keep its camera, framing, room or landscape, lighting and "
                "every object that is not mentioned exactly as they are. "
                f"New picture: {frame['show']}. "
                + " ".join(lines)
                + f" Each character appears once. Style: {doc['style']}. No text.",
                check=frame.get("check", []),
            )
    return result


def scenario(doc, shots, keyframes):
    """Build the v4 document from verified keyframe files."""
    width, height = SIZES[doc.get("format", "16:9")]
    assets = {}
    characters = {}
    for name, item in doc["cast"].items():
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
    for name, item in doc["props"].items():
        if "picture" in item:
            assets["prop-" + name] = item["picture"]
    for name, file in keyframes.items():
        if not name.startswith("set."):
            assets["key-" + name.replace(".", "-")] = str(file)
    scenes = []
    for shot in shots:
        source = shot["shot"]
        setup = doc["setups"][shot["setup"]]
        references = [
            dict(
                asset=f"cast-{name}-{i}",
                role="character",
                description=f"{name}, {doc['cast'][name].get('match', MATCH)}",
            )
            for name in shot["cast"]
            for i in range(len(pictures(doc["cast"][name])))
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
                ("actors", beat["who"]),
                ("emotion", beat.get("feel")),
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
                        speaker=say["who"],
                        language=doc.get("language", "English"),
                        text=say["text"],
                        emotion=say.get("tone", "natural"),
                    )
                )
        sound = ". ".join(filter(None, [doc.get("sound"), source.get("sound")]))
        keep = [
            "Same set, same camera and same clothing for the whole take",
            "Everything not mentioned stays still and keeps its shape, number and place",
            "Characters in view: " + (", ".join(shot["cast"]) or "none"),
            *(f"{k}: {doc['props'][k]['look']}" for k in source.get("props", [])),
            *source.get("keep", []),
        ]
        if sound:
            keep.append("Sound: " + sound)
        scene = dict(
            id=shot["id"],
            duration_seconds=shot["frames"] / FPS,
            cast=shot["cast"],
            references=references,
            starting_frame={"strategy": "generated"},
            environment=doc["places"][setup["place"]]["look"],
            visual_style=doc["style"],
            camera=setup["camera"],
            props=shot["before"],
            actions=actions,
            speech_direction=True,
            constraints=keep,
            negative_instructions=[*AVOID, *doc.get("avoid", [])],
        )
        if "light" in setup:
            scene["lighting"] = setup["light"]
        if shot["continued"]:
            scene["previous_frame"] = True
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
        checks = [
            *(dict(c, at="end") for c in source.get("end", {}).get("check", [])),
            *source.get("check", []),
        ]
        if checks:
            scene["checks"] = checks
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
        ),
        scenes=scenes,
    )
