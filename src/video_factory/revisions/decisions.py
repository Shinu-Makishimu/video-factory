"""Replay the append-only decision history against the frozen inventory."""

from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path

from video_factory.audio.master import measure
from video_factory.postprocessing import fingerprint as fp
from video_factory.postprocessing.media import info
from video_factory.storage import digest


def component(row, name):
    if name.startswith("dialogue:"):
        action = name.split(":", 1)[1]
        if not any(line.get("action_id") == action for line in row["dialogue"]):
            raise ValueError("Expected a bound dialogue action")
        return next(a["seconds"] for a in row["actions"] if a["id"] == action)
    if name not in ("native", "picture", "soundtrack", "music", "effects", "dialogue"):
        raise ValueError("Unknown component")
    return None


def validate_choice(doc, snap, row, event):
    name = event["component"]
    kind = name.split(":")[0]
    slot = component(row, name)
    if ("soundtrack" in snap and kind not in ("picture", "soundtrack")) or (
        kind == "soundtrack" and "soundtrack" not in snap
    ):
        raise ValueError("Master soundtrack conflicts with other audio")
    if kind == "dialogue" and not slot:
        raise ValueError("Select dialogue with --action")
    unit = next(u for u in snap["units"] if u["id"] == row["scene"])
    if "take" in event:
        take = doc["takes"].get(event["take"])
        if not take or kind not in take["components"] or "file" in event:
            raise ValueError("Unavailable component. Native audio is mixed")
        path = Path(take["path"])
        if take["sha256"] != event["sha256"]:
            raise ValueError("Invalid take digest")
    else:
        path = Path(event["file"]).resolve()
        if not path.is_relative_to(Path(doc["scenario"]).parent) or kind in (
            "picture",
            "native",
        ):
            raise ValueError("Use an audio file under the updated scenario directory")
    if digest(path) != event["sha256"]:
        raise ValueError(f"Changed selected asset {path}")
    if kind in ("picture", "native"):
        duration, _, _, _, audio = info(path)
        if abs(duration - unit["duration_seconds"]) > 0.001 or (
            kind == "native" and not audio
        ):
            raise ValueError("Incompatible take duration or missing mix")
        if "donor" in event or "interval" in event:
            raise ValueError("Donor ranges require prepared dialogue")
        return
    rate, count = measure(path)
    if not count:
        raise ValueError("Empty audio")
    if slot and count > round((slot[1] - slot[0]) * rate):
        raise ValueError("Donor must fit the authored slot")
    if kind == "soundtrack" and (
        rate != doc["rate"] or count < snap["soundtrack"]["end"]
    ):
        raise ValueError("Incompatible soundtrack clock")
    if "donor" in event or "interval" in event:
        if not {"donor", "interval"} <= event.keys():
            raise ValueError("Specify both --donor and --interval")
        donor = doc["takes"][event["donor"]]
        left, right = event["interval"]
        if (
            not slot
            or "file" not in event
            or "native" not in donor["components"]
            or not 0 <= left < right <= info(donor["path"])[0]
            or abs(count / rate - (right - left)) > 0.001
        ):
            raise ValueError("Expected a prepared mixed line and matching donor range")


def catalog(doc):
    """Include generated masters without modifying the frozen parent inventory."""
    takes = dict(doc["takes"])
    for event in doc["decisions"]:
        if event["op"] == "generated":
            record = event["record"]
            key = fp(record)
            if (
                key != event["take"]
                or key in takes
                or record["scene"] != event["scene"]
                or not record["run"].startswith("revision-")
            ):
                raise ValueError("Invalid generated take")
            takes[key] = record
    return takes


def state(doc, snap, args=None, *, generated=()):
    events = doc["decisions"]
    prior_count = len(events)
    for record in generated:
        events.append(
            dict(
                op="generated",
                scene=record["scene"],
                take=fp(record),
                record=record,
                time=datetime.now(timezone.utc).isoformat(),
                reason="Resolved master",
            )
        )
    doc = dict(doc, takes=catalog(doc))
    rows = deepcopy(doc["timeline"])
    by_id = {r["scene"]: r for r in rows}
    if list(by_id) != [u["id"] for u in snap["units"]] or len(by_id) != len(rows):
        raise ValueError("Timeline does not match scenario")
    for row in rows:
        row.update(locks={}, explicit=[], approval="unapproved")
    positions = {row["scene"]: i for i, row in enumerate(rows)}

    def evidence(row):
        i = positions[row["scene"]]
        return fp(
            [
                doc["baseline"],
                [(r["scene"], r["selected"]) for r in rows[max(i - 1, 0) : i + 2]],
            ]
        )

    def hashes(row):
        return {
            k: doc["takes"][v]["sha256"] if isinstance(v, str) else v["sha256"]
            for k, v in row["selected"].items()
        }

    if args:
        event = dict(
            op=args.command,
            scene=args.scene,
            time=datetime.now(timezone.utc).isoformat(),
            reason=args.reason.strip(),
        )
        for k in ("component", "take", "range", "donor", "interval"):
            if (v := getattr(args, k, None)) is not None:
                event[k] = v
        if getattr(args, "action", None):
            if event["component"] != "dialogue":
                raise ValueError("--action requires dialogue")
            event["component"] += ":" + args.action
        if getattr(args, "file", None):
            event["file"] = str(args.file.resolve())
            event["sha256"] = digest(args.file)
        if "take" in event:
            event["sha256"] = doc["takes"][event["take"]]["sha256"]
        events.append(event)
    for index, event in enumerate(events):
        row = by_id[event["scene"]]
        op = event["op"]
        if op == "generated":
            protected = set(row["explicit"]) | set(row["locks"])
            if "picture" in protected:
                raise ValueError("Cannot replace protected picture")
            row["selected"]["picture"] = event["take"]
            if "native" not in protected:
                row["selected"].pop("native", None)
                unit = snap["units"][positions[row["scene"]]]
                if "native" in event["record"]["components"] and unit["finish"].get(
                    "mix", {}
                ).get("native"):
                    row["selected"]["native"] = event["take"]
        elif op != "approve":
            name = event["component"]
            component(row, name)
            targets = rows if name == "soundtrack" else [row]
            if op == "select":
                if any(
                    name in r["locks"]
                    or name.startswith("dialogue:")
                    and "dialogue" in r["locks"]
                    for r in targets
                ):
                    raise ValueError(f"Locked {name}. Unlock first")
                for target in targets:
                    u = next(u for u in snap["units"] if u["id"] == target["scene"])
                    if "picture" in target["locks"] and (
                        (name == "soundtrack" and u.get("singing"))
                        or (
                            name.startswith("dialogue:")
                            and u["finish"].get("lip_sync", {}).get("mode")
                            in ("native", "post")
                        )
                    ):
                        raise ValueError("Locked lip performance. Unlock picture first")
                if event is events[-1] and args:
                    validate_choice(doc, snap, row, event)
                for r in targets:
                    r["selected"][name] = event.get("take") or {
                        k: event[k]
                        for k in ("file", "sha256", "donor", "interval")
                        if k in event
                    }
                    if name not in r["explicit"]:
                        r["explicit"].append(name)
            elif op == "lock":
                duration = next(
                    u["duration_seconds"]
                    for u in snap["units"]
                    if u["id"] == row["scene"]
                )
                start, end = event.get("range", [0, duration])
                if not 0 <= start < end <= duration or name in row["locks"]:
                    raise ValueError("Invalid or conflicting lock")
                if name in ("picture", "native") and name not in row["selected"]:
                    raise ValueError("Select a take before locking")
                row["locks"][name] = [start, end]
            else:
                if name not in row["locks"]:
                    raise ValueError("No matching lock")
                del row["locks"][name]
        key = evidence(row)
        if index >= prior_count:
            event.update(evidence=key, digests=hashes(row))
        if event["evidence"] != key or event["digests"] != hashes(row):
            raise ValueError("Decision evidence changed")
        if op == "approve":
            if not row["selected"].get("picture"):
                raise ValueError("Select a picture before approval")
            row["approved"] = key
    pending = False
    images = videos = 0
    for row, u in zip(rows, snap["units"], strict=True):
        if "approved" in row:
            row["approval"] = (
                "approved" if evidence(row) == row["approved"] else "stale"
            )
        selected = row["selected"]
        keys = row["fingerprints"]
        lip_audio = bool(u.get("singing") and "soundtrack" in row["explicit"]) or bool(
            u["finish"].get("lip_sync", {}).get("mode") in ("post", "native")
            and any(x.startswith("dialogue:") for x in row["explicit"])
        )
        changed = (
            selected.get("picture") != row["previous"]
            or keys.get("picture_changed", False)
            or lip_audio
        )
        conditional = bool(
            u["previous_frame"]
            and (pending or keys.get("predecessor_changed"))
            and "picture" not in row["locks"]
            and "picture" not in row["explicit"]
        )
        if row["explicit"]:
            audio = {k: v for k, v in hashes(row).items() if k != "picture"}
            if set(row["explicit"]) - {"picture"}:
                keys["audio"] = fp([keys["audio"], audio])
            if "picture" in row["explicit"] or lip_audio:
                keys["picture"] = fp(
                    [
                        keys["picture"],
                        hashes(row).get("picture"),
                        audio if lip_audio else None,
                    ]
                )
            keys["assembly"] = fp([keys["assembly"], keys["picture"], keys["audio"]])
            keys["qa"] = fp([keys["qa"], keys["assembly"]])
            row["reason"] += ", selected " + ", ".join(row["explicit"])
        row["conditional"] = conditional
        row["work"] = (
            "compare retained opening"
            if conditional
            else "reuse"
            if selected.get("picture")
            else "generate"
            if u["request"]
            else "finish source"
        )
        row["reviews"] = ["picture", "adjacent joins"] + (
            ["listen at both edges"]
            if any(n.startswith("dialogue:") for n in selected)
            else []
        )
        if u["request"] and (conditional or not selected.get("picture")):
            images += int(bool(u["request"].get("opening")))
            videos += 1 + len(u.get("continuations", []))
        pending = conditional or changed or not selected.get("picture")
    return dict(
        timeline=rows,
        changes=doc["changes"],
        unresolved=[
            s
            for s in doc["unresolved"]
            if not any(
                s.startswith(r["scene"] + ": missing verified")
                and "picture" in r["explicit"]
                for r in rows
            )
        ],
        calls=dict(opening=images, video=videos, retries=0),
        finish_models={u["id"]: u["models"] for u in snap["units"] if u["models"]},
    )
