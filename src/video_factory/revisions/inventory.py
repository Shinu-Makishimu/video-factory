"""Read-only inventory. A media receipt is evidence of identity, never approval."""

import re
from pathlib import Path

from video_factory.configuration import check
from video_factory.postprocessing import Cache, fingerprint
from video_factory.postprocessing.media import info
from video_factory.providers.replay import receipt, replay
from video_factory.qa import edited
from video_factory.storage import digest, environment, read


def versions():
    cache = Cache(None)
    return dict(
        cache.versions,
        provider=cache.version,
        overrides=environment().get("overrides", ""),
    )


def parent(run):
    if not re.fullmatch("[0-9a-f]{32}", run):
        raise ValueError("Invalid parent run")
    root = environment()["runs"]
    folder = (root / run).resolve()
    if folder.parent != root:
        raise ValueError("Invalid run root")
    plan, status = folder / "plan.json", folder / "status.json"
    snap, state = read(plan), read(status)
    if state.get("run_id") != run or state.get("status") not in (
        "completed",
        "blocked",
    ):
        raise ValueError("Expected a finished parent")
    units = snap["units"]
    entries = state.get("scenes", [state])
    ids = [u["id"] for u in units]
    if not ids or len(set(ids)) != len(ids) or len(entries) != len(ids):
        raise ValueError("Ambiguous parent scenes")
    for i, (u, e) in enumerate(zip(units, entries)):
        if (
            e.get("id", u["id"]) != u["id"]
            or u["depends_on"] != ([ids[i - 1]] if u["previous_frame"] and i else [])
            or (not i and u["previous_frame"])
        ):
            raise ValueError("Invalid parent order or dependency")
    ref = dict(
        run=run,
        scenario_sha256=snap["scenario_sha256"],
        plan=digest(plan),
        status=digest(status),
    )
    return ref, snap, entries


def script(ref, snap):
    source = Path(snap["source"])
    if source.is_file() and digest(source) == ref["scenario_sha256"]:
        doc = read(source)
    else:
        path = environment()["runs"] / ref["run"] / "script.json"
        if not path.exists() or digest(path) != ref["scenario_sha256"]:
            raise ValueError(
                "Original parent script unavailable. Restore the matching scenario"
            )
        doc = read(path)
    check(doc)
    if [s["id"] for s in doc["scenes"]] != [u["id"] for u in snap["units"]]:
        raise ValueError("Parent script does not match plan")
    return doc


def source(snap, name):
    return (Path(snap["source"]).parent / name).resolve()


def inventory(ref, snap, entries, takes):
    config = environment()
    root = config["runs"]
    selected = {}
    for u, e in zip(snap["units"], entries, strict=True):
        scene = u["id"]

        def add(path, sha, components, attempt=0, evidence=None, findings=None):
            path = Path(path).resolve()
            if not path.is_relative_to(root) and str(path) not in snap["files"]:
                raise ValueError(f"Unauthorized parent asset {path}")
            if not path.is_file():
                return None
            actual = digest(path)
            if sha and actual != sha:
                raise ValueError(f"Changed parent media {path}")
            record = dict(
                run=ref["run"],
                scene=scene,
                attempt=attempt,
                path=str(path),
                sha256=actual,
                components=components,
                evidence=evidence or {},
                findings=findings or [],
                verified=bool(sha),
            )
            key = fingerprint([ref["run"], scene, attempt, actual, components])
            takes[key] = record
            return key

        attempts = e.get("attempts", [])
        chosen = next((a["attempt"] for a in attempts if a.get("path") == edited(e)), 0)
        for a in [
            e,
            *[a for a in attempts if a.get("path") and a["attempt"] != chosen],
        ]:
            number = a.get("attempt", chosen) if a is not e else chosen
            manifest = receipt(Path(a.get("manifest") or ""))
            path = a.get("master") or manifest.get("source")
            if not path and u["finish"].get("source"):
                path = source(snap, u["finish"]["source"])
            if not path:
                path = a.get("path") or edited(e)
                if u["request"]:
                    if Path(path).is_file():
                        add(
                            path,
                            None,
                            ["picture"],
                            number,
                            dict(selected_edit=str(path), receipt="unavailable"),
                        )
                    continue
            path = Path(path).resolve()
            if not path.is_relative_to(root) and str(path) not in snap["files"]:
                raise ValueError("Unknown master root")
            if not path.is_file():
                continue
            stage = receipt(path.parent / "stage.json")
            work = path.parents[4] if stage.get("stage") == "assembly" else path.parent
            saved = receipt(work / "master.json") if u["request"] else {}
            if u["request"] and (work / "master.json").exists() and not saved:
                raise ValueError("Malformed master receipt")
            if saved and Path(saved["path"]) != path:
                raise ValueError("Master receipt path mismatch")
            hashes = {
                h
                for h in [
                    saved.get("sha256"),
                    snap["files"].get(str(path)),
                    manifest.get("sha256"),
                    a.get("sha256"),
                ]
                if h
            }
            if len(hashes) > 1:
                raise ValueError("Conflicting master receipts")
            sha = next(iter(hashes), None)
            clips = []
            if u["request"]:
                for index, c in enumerate([u["request"], *u.get("continuations", [])]):
                    clip = replay(
                        dict(master=str(path), sha256=sha),
                        index,
                        c,
                        [],
                        snap["files"],
                        config.get("outputs"),
                    )
                    for field in (
                        "planned_prompt",
                        "prompt",
                        "raw",
                        "image_prompt",
                        "planned_image_prompt",
                    ):
                        clip.pop(field, None)
                    clips.append(clip)
            evidence = dict(
                clips=clips,
                opening_sha256=saved.get("opening_sha256")
                or (clips and clips[0]["opening"]["sha256"])
                or None,
                receipt=str(work / "master.json") if saved else "unavailable",
                selected_edit=edited(e) if a is e else a.get("path"),
                media_key=saved.get("media_key"),
                review=a.get("continuity", a.get("report")),
                manifest=a.get("manifest"),
                **({"steps": a["steps"]} if "steps" in a else {}),
            )
            edit = Path(evidence["selected_edit"]).resolve()
            if edit.is_relative_to(root) and edit.is_file():
                saved_edit = receipt(edit.parent / "stage.json")
                if saved_edit.get("path") == str(edit) and saved_edit.get(
                    "sha256"
                ) == digest(edit):
                    evidence["edit_sha256"] = saved_edit["sha256"]
            evidence["edit_status"] = (
                "verified" if "edit_sha256" in evidence else "unavailable"
            )
            evidence["qa"] = a.get("qa")
            evidence["visual"] = a.get("visual_qa") or a.get("visual")
            parts = ["picture"]
            if info(path)[4] and "soundtrack" not in snap:
                parts.append("native")
            key = add(path, sha, parts, number, evidence, e.get("findings"))
            if a is e:
                selected[scene] = key
        for kind in ("effects", "dialogue", "music"):
            items = u["finish"].get(kind, [])
            for item in [items] if isinstance(items, dict) else items:
                if "file" in item:
                    path = source(snap, item["file"])
                    add(
                        path,
                        snap["files"].get(str(path)),
                        [kind],
                        evidence=dict(track=item),
                    )
        if track := snap.get("soundtrack"):
            add(
                track["path"],
                snap["files"][track["path"]],
                ["soundtrack"],
                evidence=dict(track=track),
            )
    return selected
