"""Blind comparison and explicit reviewer selection of a verified edit."""

import re
import secrets
import uuid
from pathlib import Path

from video_factory.postprocessing.media import ff
from video_factory.storage import digest, environment, read, write


def review_repair(run_id, key, decision=None, note=None):
    if not re.fullmatch("[a-f0-9]{32}", run_id) or not re.fullmatch(
        "[a-f0-9]{16}", key
    ):
        raise ValueError("Expected a run ID and 16-character attempt directory")
    base = environment()["runs"] / run_id
    root = base / "temporal" / "7.4" / key
    result = read(root / "result.json")
    folder = Path(result["folder"])
    if folder.parent != root or not result.get("preview") or result["rejected"]:
        raise ValueError("No verified preview")
    plan = read(folder / "plan.json")
    source = Path(plan["source"])
    preview = folder / "preview.mp4"
    if (
        digest(source) != plan["sha256"]
        or digest(base / "plan.json") != plan["plan_sha256"]
        or Path(read(base / "status.json")["final"]) != source
        or any(
            digest(p) != result["artifacts"].get(str(p))
            for p in (preview, folder / "master.mp4")
        )
    ):
        raise ValueError("Preview or baseline has changed")
    for stage in ("master-qa", "delivery-qa"):
        if not read(folder / stage / "checks.json")["joins"]:
            raise ValueError("Missing continuity evidence")
    clips = folder / "blind"
    mapping = folder / "blind-key.json"
    if not mapping.exists():
        if decision:
            raise ValueError("Prepare the blind clips first")
        order = [source, preview]
        if secrets.randbelow(2):
            order.reverse()
        rate = plan["before"]["fps"]
        clips.mkdir(exist_ok=True)
        items = [r for r in plan["decisions"] if r.get("method")][: result["attempted"]]
        ranges = []
        for row in sorted(items, key=lambda r: r["output"]):
            a, b = row["output"]
            a = max(0, a - round(rate))
            b = min(plan["before"]["frames"], b + round(rate))
            if ranges and a <= ranges[-1][1]:
                ranges[-1][1] = max(ranges[-1][1], b)
            else:
                ranges.append([a, b])
        hashes = {}
        for label, path in zip("AB", order):
            for i, (a, b) in enumerate(ranges):
                out = ff(
                    clips / f"{i}-{label}.mp4",
                    "-y",
                    "-ss",
                    a / rate,
                    "-i",
                    path,
                    "-t",
                    (b - a) / rate,
                    "-map",
                    "0:v",
                    "-map",
                    "0:a?",
                    "-map_metadata",
                    "-1",
                    "-c:v",
                    "libx264",
                    "-crf",
                    12,
                    "-pix_fmt",
                    "yuv420p",
                    "-c:a",
                    "aac",
                )
                hashes[out.name] = digest(out)
        write(
            mapping,
            dict(preview="AB"[order.index(preview)], frames=ranges, files=hashes),
        )
    if not decision:
        return dict(clips=str(clips), status="NEEDS_REVIEW")
    if decision not in ("A", "B", "neither") or not note or not note.strip():
        raise ValueError("Choose A, B or neither and record review evidence")
    blind = read(mapping)
    if any(digest(clips / name) != h for name, h in blind["files"].items()):
        raise ValueError("Blind clips changed")
    accepted = decision == blind["preview"]
    selected = preview if accepted else source
    record = dict(
        choice=decision,
        note=note,
        selected=str(selected),
        sha256=digest(selected),
        accepted=result["attempted"] if accepted else 0,
        rejected=0 if accepted else result["attempted"],
        unresolved=result["unresolved"] - (result["attempted"] if accepted else 0),
    )
    write(folder / "reviews" / (uuid.uuid4().hex + ".json"), record)
    return record
