"""Read saved WanGP inputs without constructing a provider or staging files."""

import hashlib
import re
from pathlib import Path

from video_factory.providers.h3 import AUDIO_GUIDES, audio_mode
from video_factory.storage import digest, read


def receipt(path):
    if path.is_file():
        try:
            data = read(path)
            if isinstance(data, dict):
                return data
        except ValueError:
            pass
    return {}


def selected_raw(entry, index):
    if not entry.get("master"):
        return None
    master = Path(entry["master"])
    if not master.is_file():
        return None
    stage = receipt(master.parent / "stage.json")
    assembled = stage.get("stage") == "assembly"
    root = master.parents[4] if assembled else master.parent
    saved = receipt(root / "master.json")
    if saved and Path(saved.get("path", "")) != master:
        return None
    hashes = [x.get("sha256") for x in (entry, saved)]
    if any(hashes) and {digest(master)} != {h for h in hashes if h}:
        return None
    if assembled:
        inputs = stage.get("inputs", [])
        if not inputs or index >= len(inputs[0]):
            return None
        raw = Path(inputs[0][index])
        if raw != root / f"clip-{index + 1:03d}" / "raw.mp4":
            return None
        return raw
    return master if index == 0 and master.name == "raw.mp4" else None


def staged_hash(value):
    match = re.fullmatch(
        r"@outputs/factory-inputs/([0-9a-f]{64})\.[a-z0-9]+", value or ""
    )
    return match[1] if match else None


def asset(value, candidates, outputs):
    sha = staged_hash(value)
    result = dict(binding=value, sha256=sha, status="unavailable")
    if not sha:
        return result
    if outputs:
        candidates = [outputs / value.removeprefix("@outputs/"), *candidates]
    for path in candidates:
        if path and Path(path).is_file() and digest(path) == sha:
            return dict(result, status="verified", path=str(path))
    return result


def prompt_hash(prompt):
    return hashlib.sha256(prompt.encode()).hexdigest() if prompt is not None else None


USES = {
    "character": ["identity", "appearance"],
    "environment": ["set", "lighting"],
    "prop": ["prop"],
    "composition": ["composition"],
    "camera": ["camera"],
    "motion": ["motion"],
    "continuity": ["continuity start"],
}


def bindings(plan, actual, roles, files, outputs, image=False):
    paths = plan.get("image_refs", [])
    sent = actual.get("image_refs") or []
    offset = (
        0
        if image
        else len(plan.get("image_prompt_type", "S" if plan.get("image_start") else ""))
    )
    sent_offset = (
        0 if image else sum(bool(actual.get(k)) for k in ("image_start", "image_end"))
    )
    prompt = plan.get("prompt", "")
    pattern = (
        r"Reference (\d+): ([\w-]+) - " if image else r"<Picture (\d+)>: ([\w-]+) - "
    )
    labels = re.findall(pattern, prompt)
    valid = [int(i) for i, _ in labels] == list(
        range(1 + offset, len(paths) + 1 + offset)
    )
    rows = []
    for i in range(max(len(paths), len(sent))):
        path = paths[i] if i < len(paths) else None
        value = sent[i] if i < len(sent) else None
        row = asset(value, [path], outputs)
        matches = bool(path and files.get(path) and files[path] == row["sha256"])
        role, origin, description = "unknown", "unknown", None
        if path and (matches or not value):
            if i < len(roles) and roles[i]["path"] == path:
                role, origin, description = (
                    roles[i]["role"],
                    "scenario",
                    roles[i]["description"],
                )
            elif (
                valid
                and files.get(path)
                and actual.get("prompt", prompt) == prompt
                and (
                    not value
                    or image
                    or bool(actual.get("image_start")) == bool(offset)
                )
            ):
                role, origin = labels[i][1], "compiled prompt"
        if not value and path and files.get(path):
            row.update(path=path, planned_sha256=files[path], status="planned only")
        rows.append(
            dict(
                row,
                number=i + 1 + sent_offset if value else None,
                planned_number=i + 1 + offset,
                planned_path=path,
                role=role,
                role_origin=origin,
                description=description,
                uses=USES.get(role, []),
                matches_plan=matches if value else None,
            )
        )
    return rows


def audio_bindings(clip, actual, recording, outputs):
    """Compare the staged audio with the selected draft or the original voices."""
    plan = clip["settings"]
    expected = clip.get("audio_sha256", {})
    flags = plan.get("audio_prompt_type", "")
    if recording and not recording["fallback"] and "sound_first" in clip:
        plan = dict(
            plan, prompt=clip["sound_first"]["prompt"], audio_guide=recording["guide"]
        )
        expected = {"audio_guide": recording["sha256"]}
        flags = "AS"
    try:
        valid = audio_mode(actual) == flags
    except ValueError:
        valid = False
    rows = {}
    for key in AUDIO_GUIDES:
        if actual.get(key) or key in expected:
            row = asset(actual.get(key), [plan.get(key)], outputs)
            valid &= row["status"] == "verified" and row["sha256"] == expected.get(key)
            rows[key] = row
    return plan, dict(mode=flags, matches_plan=valid, guides=rows)


def replay(entry, index, clip, roles, files, outputs):
    raw = selected_raw(entry, index)
    video = receipt(raw.with_name("video.json")) if raw else {}
    if (
        not raw
        or not raw.is_file()
        or video.get("status") != "saved"
        or digest(raw) != video.get("sha256")
    ):
        video = {}
    actual = video.get("settings", {})
    recording = entry.get("sound_first")
    if raw and "sound_first" in clip:
        root = raw.parent.parent if raw.parent.name.startswith("clip-") else raw.parent
        recording = receipt(root / "master.json").get("sound_first", recording)
    plan, audio = audio_bindings(clip, actual, recording, outputs)
    strategy = (
        "previous_frame"
        if clip.get("previous_frame")
        else "generated"
        if clip.get("opening")
        else "provided"
        if plan.get("image_start")
        else "reference_only"
    )
    start = actual.get("image_start")
    candidates = [plan.get("image_start")]
    generated = {}
    if strategy == "generated" and raw and video:
        generated = receipt(raw.with_name("image.json"))
        candidates.append(raw.with_name("opening.png"))
    if strategy == "previous_frame" and raw and staged_hash(start):
        # Multipart boundaries live by the master. Scene boundaries are shared.
        work = raw.parent.parent if raw.parent.name.startswith("clip-") else raw.parent
        for base in (work, work.parent):
            for path in (base / "stages").glob("*/*/latest.json"):
                if path.parent.parent.name not in ("boundary", "anchored"):
                    continue
                saved = receipt(path)
                if saved.get("sha256") == staged_hash(start):
                    candidates.append(saved.get("path"))
    opening = asset(start, candidates, outputs)
    if strategy == "reference_only" and not start and video:
        opening["status"] = "not applicable"
    if strategy == "generated":
        data = generated.get("result", {})
        job = data.get("job_id")
        reply = data.get("result", {})
        matches = [
            x
            for x in reply.get("gallery_items", [])
            if job
            and x.get("media_type") == "image"
            and x.get("task_id", "").startswith(f"mcp_{job}_")
        ]
        if (
            generated.get("status") != "saved"
            or not reply.get("success")
            or not matches
        ):
            opening = dict(
                status="unavailable", binding=start, sha256=staged_hash(start)
            )
        elif len(matches) != 1 or generated.get("sha256") != opening["sha256"]:
            opening = dict(status="ambiguous", binding=start, sha256=staged_hash(start))
    opening["uses"] = (
        ["continuity start", "composition"] if strategy != "reference_only" else []
    )
    result = dict(
        strategy=strategy,
        raw_sha256=video.get("sha256"),
        request_id=video.get("request_id"),
        retained_start=int(clip.get("previous_frame", False)),
        retained_frames=clip.get("keep_frames", plan.get("video_length")),
        opening=opening,
        raw=str(raw) if raw and video else None,
        receipt=str(raw.with_name("video.json")) if video else None,
        job_id=video.get("result", {}).get("job_id"),
        seed=actual.get("seed"),
        prompt=actual.get("prompt"),
        prompt_sha256=prompt_hash(actual.get("prompt")),
        planned_prompt=plan.get("prompt"),
        planned_prompt_sha256=prompt_hash(plan.get("prompt")),
        references=bindings(plan, actual, roles, files, outputs),
        audio=audio,
    )
    if clip.get("opening"):
        settings = generated.get("settings", {})
        result.update(
            image_job=generated.get("result", {}).get("job_id"),
            image_receipt=str(raw.with_name("image.json")) if generated else None,
            planned_image_prompt=clip["opening"].get("prompt"),
            image_prompt=settings.get("prompt"),
            image_prompt_sha256=prompt_hash(settings.get("prompt")),
            image_references=bindings(
                clip["opening"], settings, roles, files, outputs, True
            ),
        )
    if actual.get("video_guide"):
        result["guide"] = dict(
            asset(actual["video_guide"], [plan.get("video_guide")], outputs),
            uses=["motion"],
        )
    return result
