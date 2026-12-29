"""Turn one framing proposal at a time into a checked direction."""

import json
import os
import re

from .director import lint
from .director.document import EMPTY, FILES, visible
from .director.props import HIDDEN, prop_question, question_key, skip_reason
from .storage import DATA
from .writer_story import (
    BOOL,
    FIELDS,
    TEXT,
    Rejected,
    advance,
    array,
    changes,
    cut,
    english,
    people,
    record,
)

CHECK = FIELDS["shots"]["items"]["properties"]["check"]["items"]["properties"]
COUNT = EMPTY[0]["ask"]
CROWD = re.compile(
    r"\b(people|persons?|characters?|crowds?|crowded|groups?|audience|passersby|passers-by|"
    r"pedestrians?|visitors?|guests?|customers?|workers?|figures?|"
    r"humans?|wom[ae]n|m[ae]n|boys?|girls?|children|child|adults?|extras?|bystanders?)\b",
    re.I,
)
PARTIAL = re.compile(
    r"\b(halfway|half[ -]?(in|out)|partly|partially|entering|leaving|stepping (in|out))\b",
    re.I,
)


def shots(count):
    return record(
        setup=TEXT,
        camera=TEXT,
        framed=array(TEXT),
        props=array(TEXT),
        start=TEXT,
        end=TEXT,
        actions=array(
            record(do=TEXT, tone=TEXT, steps=BOOL), minItems=count, maxItems=count
        ),
        checks=array(
            record(ask=TEXT, **{"is": CHECK["is"], "at": CHECK["at"]}), maxItems=2
        ),
    )


def dressed(noun, outfit):
    """An outfit replaces the whole look, so it has to say who wears it."""
    noun, outfit = noun.strip(), outfit.strip()
    if re.search(rf"\b{re.escape(noun)}\b", outfit, re.I):
        return outfit
    return f"{noun} wearing {outfit}"


def direction(story, pictures, folder, aspect, seed):
    paths = {}
    for p in pictures:
        try:
            paths[p["alias"]] = os.path.relpath(p["path"], folder).replace("\\", "/")
        except ValueError:  # Different drives
            paths[p["alias"]] = p["path"].as_posix()
    doc = dict(
        direction=1,
        title=story["title"],
        language=story["language"],
        style=story["style"],
        sound=story["sound"],
        format=aspect,
        seed=seed,
        setups={},
        shots=[],
    )
    if not re.search(r"\b(no|without) music\b", doc["sound"], re.I):
        doc["sound"] += ", no music"
    if any(b["line"] for s in story["scenes"] for b in s["beats"]):
        doc["dialogue"] = "sound_first"
    for source, group in (
        ("characters", "cast"),
        ("places", "places"),
        ("props", "props"),
    ):
        doc[group] = {}
        for item in story[source]:
            entry = {
                k: item[k].strip()
                for k in ("look", "noun", "voice", "starts")
                if item.get(k)
            }
            if item.get("unseen"):
                entry["unseen"] = True
            if item.get("outfits"):
                entry["looks"] = {
                    o["id"]: dict(look=dressed(item["noun"], o["look"]))
                    for o in item["outfits"]
                }
            if item["picture"]:
                entry["picture"] = paths[item["picture"]]
            doc[group][item["id"]] = entry
    return doc


def takes(story):
    states = {p["id"]: p["starts"].strip() for p in story["props"]}
    places = {p["id"]: p for p in story["places"]}
    unseen = {p["id"] for p in story["characters"] if p["unseen"]}
    for number, scene in enumerate(story["scenes"], 1):
        present = set(scene["present"])
        place = places[scene["place"]]
        meanwhile = {
            k: v for k, v in changes(scene, "meanwhile").items() if states[k] != v
        }
        states.update(meanwhile)
        for beats in cut(scene["beats"], present, unseen):
            before = {key: states[key] for key in scene["props"]}
            opening = sorted(present)
            for beat in beats:
                present = advance(present, beat)
                states.update(changes(beat))
            yield dict(
                scene=number,
                place=place["id"],
                look=place["look"],
                light=scene["light"].strip() or place["light"],
                present=opening,
                final=sorted(present),
                props=before,
                after={k: states[k] for k in before},
                wear={w["who"]: w["outfit"] for w in scene["wear"]},
                beats=beats,
                meanwhile=meanwhile,
            )
            meanwhile = {}


def actions(doc, beats, proposals):
    result = []
    for beat, action in zip(beats, proposals, strict=True):
        who = people(beat)
        line = beat["line"]
        tone = action["tone"].strip()
        move = dict(do=action["do"], seconds=beat["seconds"], who=who)
        if any(
            b["line"]
            and re.search(r"(?<!\w)" + re.escape(b["line"]) + r"(?!\w)", text, re.I)
            for b in beats
            for text in (move["do"], tone)
        ):
            raise Rejected("Убери текст реплики из actions")
        # Steps can be aligned only for one silent walker, so drop a wrong mark.
        if action["steps"] and not line and len(visible(doc, who)) == 1:
            move["steps"] = True
        if line:
            move["say"] = dict(who=beat["speaker"], text=line)
            if tone:
                move["say"]["tone"] = tone
        elif tone:
            move["feel"] = tone
        if beat["changes"]:
            move["change"] = changes(beat)
        result.append(move)
    return result


def checks(doc, take, answer, shot, opening, closing, last):
    """Ask about people only where the number is certain, about props while in sight."""
    film = []
    frames = {"start": [], "end": []}
    if not CROWD.search(take["look"]):
        for at, names in (("start", opening), ("end", closing)):
            show = last["show"] if at == "start" and at not in shot else answer[at]
            if PARTIAL.search(show) or len(names) > CHECK["is"]["maximum"]:
                continue
            count = {"ask": COUNT, "is": len(names)}
            frames[at].append(count)
            film.append(dict(count, at=at))
    known = {question_key(COUNT)}
    for name in shot["props"]:
        for at, states in (("start", take["props"]), ("end", take["after"])):
            state = states[name].strip().rstrip(".")
            if HIDDEN.search(state) or len(state.split()) > 6:
                continue
            ask, keys = prop_question(doc, name, state)
            known.update(keys)
            frames[at].append({"ask": ask, "is": True, "weight": "prefer"})
            # The factory itself asks a finished take about simple states.
            if at == "end" and skip_reason(state):
                film.append({"ask": ask, "is": True, "at": at, "weight": "prefer"})
    for item in answer["checks"]:
        if question_key(item["ask"]) in known:
            continue
        film.append(dict(item, weight="prefer"))
        for at in frames:
            if item["at"] in (at, "all"):
                question = {"ask": item["ask"], "is": item["is"], "weight": "prefer"}
                frames[at].append(question)
    for at, asked in frames.items():
        if at in shot and asked:
            shot[at]["check"] = asked
    if film:
        shot["check"] = film


def binding(doc, shot):
    """The next shot goes on from this last frame, so its props have to be right."""
    if "check" not in shot.get("end", {}):
        return shot
    keys = set()
    for name in shot["props"]:
        state = doc["props"][name]["starts"]
        for item in doc["shots"]:
            state = item.get("start", {}).get("state", {}).get(name, state)
            for beat in item["beats"]:
                state = beat.get("change", {}).get(name, state)
            if item["id"] == shot["id"]:
                break
        state = state.strip().rstrip(".")
        if not skip_reason(state):
            keys.update(prop_question(doc, name, state)[1])
    asked = [
        dict(c, weight="must") if question_key(c["ask"]) in keys else c
        for c in shot["end"]["check"]
    ]
    return dict(shot, end=dict(shot["end"], check=asked))


def lit(doc, setup, light):
    """Return the setup with this view and light, named anew if there is none yet."""
    known = doc["setups"][setup]
    if known["light"] == light:
        return setup, known
    root = known.get("relight", setup)
    for name, item in doc["setups"].items():
        if root in (name, item.get("relight")) and item["light"] == light:
            return name, item
    number = 2
    while f"{root}_{number}" in doc["setups"]:
        number += 1
    entry = {k: v for k, v in known.items() if k != "relight"}
    return f"{root}_{number}", dict(entry, light=light, relight=root)


def assemble(doc, take, answer, cameras, target):
    setup = answer["setup"]
    if setup in FILES:
        raise Rejected("Зарезервированный id, выбери другой setup")
    known = doc["setups"].get(setup)
    if known and known["place"] != take["place"]:
        raise Rejected("setup занят в другом месте, выбери новый id")
    if known:
        setup, known = lit(doc, setup, take["light"])
    errors = []
    for key in ("camera", "start", "end"):
        if answer[key].strip():
            english(errors, key, answer[key])
    for action in answer["actions"]:
        english(errors, "do", action["do"])
        if action["tone"].strip():
            english(errors, "tone", action["tone"])
    for item in answer["checks"]:
        english(errors, "ask", item["ask"])
    if errors:
        raise Rejected("; ".join(errors))
    beats = take["beats"]
    required = list(dict.fromkeys(p for b in beats for p in people(b)))
    framed = answer["framed"]
    allowed = visible(doc, [*take["present"], *required])
    if set(framed) - set(allowed) or len(set(framed)) != len(framed):
        raise Rejected(f"framed: только видимые участники без повторов из {allowed}")
    opening = [p for p in framed if p in take["present"]]
    closing = [p for p in framed if p in take["final"]]
    last = cameras.get(setup)
    same = last and last["scene"] == take["scene"]
    matches = same and set(opening) == set(last["cast"])
    adjacent = same and doc["shots"][-1]["setup"] == setup
    if adjacent and not matches:
        raise Rejected(
            f"Сохрани {last['cast']} в начале или выбери другую камеру (новый setup)"
        )
    if missing := set(visible(doc, required)) - set(framed):
        raise Rejected(f"Добавь в framed: {sorted(missing)}")
    # A prop outside the picture would be checked in vain and spoil good takes.
    if odd := set(answer["props"]) - set(take["props"]):
        raise Rejected(f"props: нет в сцене {sorted(odd)}, есть {list(take['props'])}")
    changed = [k for b in beats for k in changes(b)]
    props = list(dict.fromkeys([*changed, *answer["props"]]))
    cast = list(dict.fromkeys(framed + required))
    shot = dict(
        id=f"shot_{len(doc['shots']) + 1:03}",
        setup=setup,
        cast=cast,
        props=props,
        beats=actions(doc, beats, answer["actions"]),
    )
    if wear := {p: o for p, o in take["wear"].items() if p in framed}:
        shot["wear"] = wear
    if not matches or any(last["props"][k] != take["props"][k] for k in props):
        shot["start"] = dict(show=answer["start"], cast=opening)
        if last:
            shot["start"]["cut"] = True
        if take["meanwhile"]:
            shot["start"]["state"] = take["meanwhile"]
    if any(b["changes"] or b["enters"] or b["leaves"] for b in beats):
        shot["end"] = dict(show=answer["end"], cast=closing)
    checks(doc, take, answer, shot, opening, closing, last)
    camera = known or dict(
        place=take["place"],
        camera=answer["camera"],
        light=take["light"],
    )
    shots = list(doc["shots"])
    if "start" not in shot:
        index = max(i for i, s in enumerate(shots) if s["setup"] == setup)
        shots[index] = binding(doc, shots[index])
    candidate = dict(doc, setups={**doc["setups"], setup: camera}, shots=[*shots, shot])
    try:
        lint(target, candidate)
    except ValueError as exc:
        raise Rejected(str(exc)) from exc
    cameras[setup] = dict(
        scene=take["scene"],
        cast=closing,
        props=take["after"],
        in_a_row=last["in_a_row"] + 1 if adjacent else 1,
        show=answer["end"].strip() or shot["beats"][-1]["do"],
    )
    return candidate


def direct_story(writer, story, plan, pictures, target, aspect, seed):
    doc = direction(story, pictures, target.parent, aspect, seed)
    rules = (DATA / "docs/writer-scene-prompt.md").read_text(encoding="utf8")
    cameras = {}
    previous = None
    for number, take in enumerate(plan, 1):
        writer.log(f"Шот {number}, сцена {take['scene']}")
        known = {
            k: dict(v, last=cameras[k])
            for k, v in doc["setups"].items()
            if v["place"] == take["place"]
        }
        here = set(take["present"]) | {p for b in take["beats"] for p in people(b)}
        context = dict(
            style=doc["style"],
            format=aspect,
            cast={
                k: {
                    field: value
                    for field, value in v.items()
                    if field not in ("picture", "voice")
                }
                for k, v in doc["cast"].items()
                if k in here
            },
            objects={k: doc["props"][k]["look"] for k in take["props"]},
            **take,
            cameras=known,
            previous=previous,
        )
        base = [
            dict(role="system", content=rules),
            dict(role="user", content=json.dumps(context, ensure_ascii=False)),
        ]

        def accept(answer, draft, last):
            return assemble(doc, take, answer, cameras, target)

        doc = writer.refine(base, shots(len(take["beats"])), 2500, accept)
        shot = doc["shots"][-1]
        previous = dict(
            setup=shot["setup"], beats=shot["beats"], last=cameras[shot["setup"]]
        )
    return doc
