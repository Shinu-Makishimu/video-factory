import re

from .sections import performance


def bindings(s):
    # Providers number the start, then the end, then the ordered references.
    offset = int(s["starting_frame"]["strategy"] != "reference_only")
    return list(enumerate(s["references"], 1 + offset + ("ending_frame" in s)))


def speech_direction(actions):
    elapsed = 0
    windows = []
    for action in actions:
        end = elapsed + action["duration_seconds"]
        if line := action.get("_speech"):
            windows.append(
                f"{elapsed:g}-{end:g}s {line['speaker']} only in {line['language']}"
            )
        elapsed = end
    if not windows:
        return "Audio: no speech or narration throughout. Keep mouths closed. Ambient sound only."
    return (
        "Audio: "
        + "; ".join(windows)
        + ". Say only the scripted words once. Listeners keep mouths closed. "
        "Outside these windows, no voices or mouth movement. Keep ambient sound."
    )


def prompt(s, ordered=None, voices=None, *, kept=False):
    speakers = list(voices or ())

    def spoken(line):
        name = line["speaker"]
        if kept:
            visible = bool(s["characters"][name].get("reference_assets"))
            return f"{name} ({line.get('emotion', 'natural')}) {performance(visible)}"
        if name not in speakers:
            speakers.append(name)
        number = speakers.index(name) + 1
        voice = (
            f" in the voice referenced from <Audio {number}>" if name in voices else ""
        )
        return (
            f"{name} ({line.get('emotion', 'natural')}) says once{voice}, "
            f"(S{number}) <d>[{line['language']}] {line['text']}</d>"
        )

    ordered = bindings(s) if ordered is None else ordered
    common = []
    if "ending_frame" in s:
        common.append(
            "The shot opens on <Picture 1> and its action arrives naturally at "
            "<Picture 2>, the final frame, in the same set and framing."
        )
    for i, ref in ordered:
        common.append(f"<Picture {i}>: {ref['role']} - {ref['description']}.")
    for name, char in s.get("characters", {}).items():
        pictures = [
            f"<Picture {i}>"
            for i, r in ordered
            if r["asset"] in char.get("reference_assets", [])
            and r["role"] == "character"
        ]
        if set(char.get("reference_assets", [])) - {
            r["asset"] for _, r in ordered if r["role"] == "character"
        }:
            raise ValueError(f"Missing character reference binding for {name}")
        common.append(
            name
            + ": "
            + ", ".join(
                pictures + ([char["appearance"]] if char.get("appearance") else [])
            )
            + "."
        )
    for label, key in [
        ("Environment", "environment"),
        ("Visual style", "visual_style"),
        ("Opening", "opening_composition"),
        ("Camera", "camera"),
        ("Lighting", "lighting"),
    ]:
        if s.get(key):
            common.append(label + ": " + s[key] + ".")
    if s.get("constraints"):
        common.append("Constraints: " + "; ".join(s["constraints"]) + ".")
    if s.get("negative_instructions"):
        common.append("Avoid: " + "; ".join(s["negative_instructions"]) + ".")
    if s.get("speech_direction") and not kept:
        common.append(speech_direction(s["actions"]))
    states = dict(s.get("props", {}))
    elapsed = 0
    actions = []
    for a in s["actions"]:
        before = dict(states)
        for key, change in a.get("transitions", {}).items():
            states[key] = change["to"]
        action = a["action"]
        if kept:
            for text in (
                line["text"] for line in s["dialogue"] if "action_id" not in line
            ):
                action = re.sub(r"(?<!\w)" + re.escape(text) + r"(?!\w)", "", action)
        bits = [action]
        if line := a.get("_speech"):
            bits.append(
                spoken(line)
                if voices or kept
                else f'{line["speaker"]} ({line["language"]}, {line.get("emotion", "natural")}) says once: "{line["text"]}"'
            )
        for label, key in [
            ("Actors", "actors"),
            ("Expression", "emotion"),
            ("Camera", "camera"),
            ("Lighting", "lighting"),
            ("Start", "initial_state"),
            ("End", "final_state"),
        ]:
            value = a.get(key)
            if value:
                bits.append(
                    label
                    + ": "
                    + ("; ".join(value) if isinstance(value, list) else value)
                    + "."
                )
        if before:
            bits.append(
                "Objects before: "
                + "; ".join(k + ": " + v for k, v in before.items())
                + "."
            )
        if states:
            bits.append(
                "Objects after: "
                + "; ".join(k + ": " + v for k, v in states.items())
                + "."
            )
        actions.append((elapsed, elapsed + a["duration_seconds"], " ".join(bits)))
        elapsed += a["duration_seconds"]
    ending = (
        (" Ending: " + s["ending_composition"] + ".")
        if s.get("ending_composition")
        else ""
    )
    temporal = (
        " ".join(
            common
            + [
                f"From {start:g} to {end:g} seconds: {text}"
                for start, end, text in actions
            ]
        )
        + ending
    )
    for key, value in s.get("continuity", {}).items():
        temporal += f" {key}: {value}."
    for line in s.get("dialogue", []):
        if "action_id" in line:
            continue
        if voices or kept:
            temporal += " " + spoken(line)
            continue
        temporal += f" {line['speaker']} ({line['language']}, {line.get('emotion', '')}): {line['text']}"
    if not voices or kept:
        return temporal
    definitions = []
    retention = []
    for i, name in enumerate(voices, 1):
        definitions.append(
            f"<Audio {i}> supplies only the voice timbre for {name} (S{i}), "
            "without copying its original words or background noise."
        )
        retention.append(
            f"<Audio {i}> (heard in [Shot 1]): reference - retain only {name}'s "
            "vocal timbre. Never copy the sample's words."
        )
    return "\n".join(
        [
            "subject_definitions:",
            *definitions,
            "summary:",
            "[reference generation + audio reference] Perform the scripted dialogue.",
            "retention_analysis:",
            *retention,
            "detailed_description:",
            "[Shot 1] " + temporal,
            "overall_soundscape: Natural ambience and the scripted voices.",
            "non_diegetic_music: N/A",
        ]
    )
