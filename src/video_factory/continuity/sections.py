"""Write the six-section Ref2VA prompt documented for MiniMax H3."""


def sentence(text):
    text = text.strip()
    return text if text.endswith((".", "!", "?")) else text + "."


def performance(visible):
    if not visible:
        return "is heard off screen and remains outside the picture."
    return (
        "is speaking with natural lip movements synchronized to the soundtrack "
        "only if the design has a mouth."
    )


def listeners(subjects, speaker):
    """Say whose voice it is not. Otherwise the only face in view mouths the words."""
    silent = [label for name, label in subjects.items() if name != speaker]
    if not silent:
        return ""
    verb = "listen" if len(silent) > 1 else "listens"
    # Naming a mouth would draw one onto a design that has none.
    return f"Meanwhile {' and '.join(silent)} only {verb}, silent, with a still face."


def compose(scene, ordered, voices, *, kept=False):
    """Describe one take as prose. Pictures and voices get stable numbered names."""
    seconds = scene["duration_seconds"]
    started = scene["starting_frame"]["strategy"] != "reference_only"
    anchors = []
    retention = []
    exception = (
        ", except for the scripted prop changes"
        if any(a.get("transitions") for a in scene["actions"])
        else ""
    )
    if started:
        anchors.append((0, 1))
        retention.append(
            "<Picture 1> (appears in [Shot 1]): fully_preserved - the set, framing, "
            f"light, clothing and place of everything stay as they are{exception}."
        )
    if "ending_frame" in scene:
        anchors.append((seconds, 2))
        retention.append(
            "<Picture 2> (appears in [Shot 1]): fully_preserved - it is the last "
            "frame, reached by one continuous movement."
        )
    subjects = {}
    definitions = []
    owners = {
        asset: name
        for name, entry in scene.get("characters", {}).items()
        for asset in entry.get("reference_assets", [])
    }
    labels = {}
    for i, ref in ordered:
        # The planner checks this exact binding of every picture.
        binding = f"<Picture {i}>: {ref['role']} - {ref['description']}"
        owner = owners.get(ref["asset"], ref["asset"])
        if owner in labels:
            definitions.append(sentence(f"{labels[owner]} is also shown in {binding}"))
            continue
        label = labels[owner] = f"<Subject {len(labels) + 1}>"
        name = ""
        if ref["asset"] in owners:
            subjects[owner] = label
            look = scene["characters"][owner].get("appearance")
            name = f"{owner}, {look}, " if look else f"{owner} "
        definitions.append(sentence(f"{label} is {name}from {binding}"))
        retention.append(
            f"{label} (appears in [Shot 1]): fully_preserved - identity, shape, "
            f"proportions, colours and clothing stay unchanged{exception}."
        )
    for name, entry in scene.get("characters", {}).items():
        if name not in subjects:
            look = entry.get("appearance", "a voice from outside the picture")
            definitions.append(sentence(f"{name} is heard but never visible: {look}"))
    speakers = list(voices)
    for i, name in enumerate(() if kept else voices, 1):
        who = subjects.get(name, name)
        definitions.append(
            f"<Audio {i}> supplies the voice timbre, accent and delivery identity for "
            f"{who} (S{i}); its words, timing and background noise are not copied."
        )
        retention.append(
            f"<Audio {i}>: reference - retain only the stable vocal identity for "
            f"(S{i}); generate the requested words and performance anew."
        )
    style = scene.get("visual_style", "natural photography")
    body = [sentence(f"The target video is one uninterrupted take, {style}")]
    body.append("[Shot 1]")
    if started:
        body.append(
            "Continue directly from <Picture 1>, preserving its subjects, clothes, "
            f"composition, set and light{exception}."
        )
    moves = [a["camera"] for a in scene["actions"] if a.get("camera")]
    if not moves:
        body.append(
            "The camera stands on a tripod and keeps exactly this framing until the end."
        )
    if not started:
        # With a starting picture any other description pulls the shot away from it.
        body.extend(
            sentence(scene[key]) for key in ("environment", "camera") if scene.get(key)
        )
    if scene.get("lighting"):
        body.append(sentence("Light: " + scene["lighting"]))
    body.extend(sentence(c) for c in scene.get("constraints", []))
    if avoid := scene.get("negative_instructions"):
        body.append(sentence("The take is free of " + ", ".join(avoid)))
    lines = [a["_speech"]["speaker"] for a in scene["actions"] if a.get("_speech")]
    if any(name in subjects for name in lines):
        # A mouth demanded of a robot or a tin can would be drawn onto it.
        body.append(
            "Speech is performed in sync, with natural lip movement only if the "
            "design has a mouth."
        )
    if lines and not kept:
        body.append(
            "Only the quoted words are spoken, each line once, with no extra "
            "words before, between or after the lines."
        )
    elif not lines and scene.get("speech_direction"):
        body.append("Nobody speaks.")
    states = dict(scene.get("props", {}))
    for action in scene["actions"]:
        for key, change in action.get("transitions", {}).items():
            states[key] = change["to"]
    body.extend(sentence(f"At the end the {k} is {v}") for k, v in states.items())
    elapsed = 0
    several = len(scene["actions"]) > 1
    for action in scene["actions"]:
        end = elapsed + action["duration_seconds"]
        if several:
            body.append(f"From {elapsed:.1f} to {end:.1f} seconds:")
        body.append(sentence(action["action"]))
        if action.get("emotion"):
            body.append(sentence("The mood is " + action["emotion"]))
        if action.get("camera"):
            body.append(sentence("Camera: " + action["camera"]))
        if line := action.get("_speech"):
            name = line["speaker"]
            if name not in speakers:
                speakers.append(name)
            number = speakers.index(name) + 1
            voice = (
                f" using the voice identity from <Audio {number}>"
                if name in voices and not kept
                else ""
            )
            delivery = (
                performance(name in subjects)
                if kept
                else f"says exactly, <d>[{line['language']}] {line['text']}</d>"
            )
            body.append(
                f"{subjects.get(name, name)} (S{number}){voice}, "
                f"{line.get('emotion', 'natural')}, {delivery}"
            )
            if quiet := listeners(subjects, name):
                body.append(quiet)
        elapsed = end
    # Whatever follows the last line may be read aloud: keep it short and visual.
    if line:
        body.append(f"Then {subjects.get(name, name)} falls silent.")
    voiced = ""
    if lines and not kept:
        voiced = (
            ". Clean synchronized speech in the quoted lines only, plain location "
            "sound in every pause, no other voices"
        )
    elif not lines and scene.get("speech_direction"):
        voiced = ", no voices"
    tags = ["reference generation"] + (
        ["audio reference"] if voices and not kept else []
    )
    return "\n".join(
        [
            *(
                f"For the target video, at {at:.2f} seconds into the target video, "
                f"<Picture {i}> (from [Shot 1]) is fully referenced."
                for at, i in anchors
            ),
            "subject_definitions:",
            *(definitions or ["N/A"]),
            "summary:",
            f"[{' + '.join(tags)}] One continuous {seconds:.1f}-second shot"
            + (" that starts from <Picture 1>" if started else "")
            + (" and ends on <Picture 2>." if "ending_frame" in scene else ".")
            + (
                " The dialogue is complete as quoted, with no extra words before or "
                "after it."
                if lines and not kept
                else ""
            ),
            "retention_analysis:",
            *(retention or ["N/A"]),
            "detailed_description:",
            " ".join(body),
            "overall_soundscape: "
            + sentence(scene.get("soundscape", "Quiet natural ambience") + voiced),
            "non_diegetic_music: N/A",
        ]
    )
