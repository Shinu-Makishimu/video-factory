"""Compile reviewed shots into keyframe orders and a v4 scenario."""

from .document import (
    AVOID,
    EMPTY,
    FPS,
    MATCH,
    SIZES,
    person,
    pictures,
    sources,
    visible,
)
from .props import cast_checks, listener_checks, species, subject_name


def decorated(doc, name):
    return any(doc["setups"][s].get("overlays") for s in sources(doc, name))


def orders(doc, shots):
    """List keyframes in dependency order. References come before the prompt text."""
    result = {}
    used = {}
    for shot in shots:
        # The set another one is made from has to be drawn first.
        used.update(dict.fromkeys(sources(doc, shot["setup"])))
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
        if "relight" in setup:
            result["set." + name] = dict(
                refs=[],
                base="set." + setup["relight"],
                whole=True,
                relight=True,
                prompt="Turn Reference 1 into the same place at another time. The "
                f"light is now: {setup['light']}. Repaint the sky, the shadows and all "
                "colours to match this light. Same camera, same objects, nobody there. "
                f"Style: {doc['style']}. No new text.",
                check=EMPTY,
            )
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
    # Setups whose camera or light has changed: their empty set no longer matches.
    altered = set()
    # Who was in view when a take began, as far as the script tells.
    opened = {}
    finales = {}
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
            if shot["setup"] not in altered:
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
        checks = shot["checks"]
        if source.get("check_cast", True):
            seen = visible(doc, shot["cast"])
            checks = [
                *checks,
                *cast_checks(len(seen)),
                *listener_checks(doc, shot, seen),
            ]
        if checks:
            scene["checks"] = checks
        seen = set(visible(doc, shot["cast"]))
        if shot["continued"]:
            present = opened[shot["continued"]]
        else:
            frame = finales.get(shot["start"].get("use"), shot["start"])
            present = set(frame.get("cast", seen))
        opened[shot["id"]] = seen
        finales[shot["id"] + ".end"] = {"cast": seen, **source.get("end", {})}
        if seen and seen <= present:
            scene["opening_shows_cast"] = True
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
        if moving or "light" in source:
            altered.add(shot["setup"])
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
