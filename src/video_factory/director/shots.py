"""Check a direction shot by shot before any inference."""

import re
import subprocess
from math import isfinite
from pathlib import Path

from video_factory.audio.master import decoded_length
from video_factory.providers.h3 import MAX_WINDOW, padded_length

from .document import (
    FASTEST,
    FPS,
    LONGEST,
    MAX_DURATION,
    RATE,
    chatty,
    seconds,
    sources,
    visible,
    words,
)
from .overlays import validate
from .props import shot_checks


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
    latest = {}
    # The number of the shot that opened with a new state of the prop.
    staged = {}
    for name, setup in doc["setups"].items():
        try:
            sources(doc, name)
        except ValueError as exc:
            problems.append(str(exc))
        for number, layer in enumerate(setup.get("overlays", []), 1):
            try:
                validate(layer)
            except ValueError as exc:
                problems.append(f"setup {name}: overlay {number}: {exc}")
        if setup["place"] not in doc["places"]:
            problems.append(f"setup {name}: unknown place {setup['place']}")
        elif "relight" in setup:
            source = doc["setups"].get(setup["relight"], {"relight": name})
            if "relight" in source or source["place"] != setup["place"]:
                problems.append(
                    f"setup {name}: relight needs a drawn setup of the same place"
                )
            if "light" not in setup or {"picture", "crop"} & setup.keys():
                problems.append(
                    f"setup {name}: relight needs light and no picture or crop"
                )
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
        for prop, state in shot.get("start", {}).get("state", {}).items():
            if prop in states:
                states[prop] = state
                staged[prop] = len(shots)
            else:
                problems.append(where + f"start.state: unknown prop {prop}")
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
            if "sound" in beat and length < 1:
                problems.append(at + "a sound needs at least one second")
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
        earlier = latest.get(shot["setup"])
        continued = None
        if start is None:
            if not earlier:
                problems.append(where + "describe start, this setup is new")
            elif "end" in earlier["shot"]:
                start = {"use": earlier["id"] + ".end"}
            else:
                continued = earlier["id"]
                notes.append(where + f"continues from the last frame of {continued}")
            if earlier and (
                stale := [k for k in props if staged.get(k, -1) > shots.index(earlier)]
            ):
                problems.append(
                    where + f"{', '.join(stale)} changed off screen since "
                    f"{earlier['id']}, describe a new start with cut"
                )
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
        spoken = sum(words(b["say"]["text"]) for b in beats if b.get("say"))
        if chatty(spoken, frames / FPS):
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
        latest[shot["setup"]] = item
    if sum(s["frames"] for s in shots) > MAX_DURATION * FPS:
        problems.append(f"the film exceeds {MAX_DURATION} seconds")
    if problems:
        raise ValueError("; ".join(problems))
    continued = {s["continued"] for s in shots if s["continued"]}
    for shot in shots:
        shot["checks"] = shot_checks(doc, shot, shot["id"] in continued, notes)
        if not shot["checks"]:
            notes.append(f"shot {shot['id']}: nothing to check, mistakes will pass")
    return shots, notes
