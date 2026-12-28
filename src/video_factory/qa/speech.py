"""Advisory transcription against the immutable script for a completed run."""

import re
from difflib import SequenceMatcher
from pathlib import Path

from video_factory.planner import dialogue_slots
from video_factory.qa.speech_chain import words
from video_factory.storage import digest, environment, read


def compare(scene, transcript):
    lines = scene.get("dialogue", [])
    slots = list(dialogue_slots(scene))
    script = (
        [dict(line, start=start, end=end) for line, start, end in slots]
        if slots
        else lines
    )
    expected = []
    owners = []
    for i, line in enumerate(script):
        tokens = words(line["text"])
        expected.extend(tokens)
        owners.extend([i] * len(tokens))
    observed = words(transcript)
    changes = []
    for op, i, j, k, stop in SequenceMatcher(
        None, expected, observed, autojunk=False
    ).get_opcodes():
        if op == "equal":
            continue
        indices = owners[i:j] if i < j else owners[max(0, i - 1) : i + 1]
        changes.append(
            dict(
                kind=op,
                expected=expected[i:j],
                heard=observed[k:stop],
                lines=sorted(set(indices)),
            )
        )
    return dict(
        scene=scene["id"],
        script=script,
        transcript=transcript,
        changes=changes,
        needs_review=bool(changes),
    )


def audit(run_id, model, language=None):
    if not re.fullmatch("[a-f0-9]{32}", run_id):
        raise ValueError("Invalid run ID")
    root = environment()["runs"] / run_id
    snapshot = read(root / "plan.json")
    state = read(root / "status.json")
    if state["status"] != "completed" or "soundtrack" in snapshot:
        raise ValueError("Requires a completed run without a master soundtrack")
    source = Path(snapshot["source"])
    if digest(source) != snapshot["scenario_sha256"]:
        raise ValueError("Scenario changed since render")
    scenes = read(source)["scenes"]
    if not (model / "tokenizer.json").is_file():
        raise ValueError(
            "Supply a local faster-whisper model directory with tokenizer.json"
        )
    from faster_whisper import WhisperModel

    recognizer = WhisperModel(
        str(model), device="cpu", compute_type="int8", local_files_only=True
    )
    outputs = {s["id"]: s["final"] for s in state.get("scenes", [])}
    reports = []
    for scene in scenes:
        if any(
            "file" in t and "text" not in t
            for t in scene.get("finish", {}).get("dialogue", [])
        ):
            raise ValueError("Supply text for each finished dialogue file")
        if scene.get("finish", {}).get("dialogue"):
            if scene.get("dialogue"):
                raise ValueError("Mixed scripts require action_id and replacement_file")
            scene["dialogue"] = sorted(
                scene["finish"]["dialogue"], key=lambda t: t["start"]
            )
        media = outputs[scene["id"]] if len(scenes) > 1 else state["final"]
        segments, _ = recognizer.transcribe(
            media, language=language, condition_on_previous_text=False
        )
        transcript = " ".join(s.text.strip() for s in segments)
        if "actions" not in scene and not scene.get("dialogue"):
            reports.append(
                dict(
                    scene=scene["id"],
                    script=[],
                    transcript=transcript,
                    changes=[],
                    needs_review=True,
                    reason="unknown_script",
                )
            )
        else:
            reports.append(compare(scene, transcript))
    if not reports:
        raise ValueError("No scenes to review")
    return dict(
        run_id=run_id,
        model=str(model),
        needs_review=any(r["needs_review"] for r in reports),
        reports=reports,
    )
