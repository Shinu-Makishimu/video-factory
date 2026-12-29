"""Stable ID comparison, authored timing and dependency fingerprints."""

from video_factory.planner import plan
from video_factory.postprocessing import fingerprint as fp
from video_factory.postprocessing.media import info
from video_factory.qa.replay import beats
from video_factory.storage import read

from .inventory import inventory, parent, script, source, versions


def compare(old, new, mapping):
    if len(set(old)) != len(old) or len(set(new)) != len(new):
        raise ValueError("Ambiguous IDs")
    if set(mapping) - set(old):
        raise ValueError("Unknown mapping source")
    mapped = [name for key in old for name in mapping.get(key, [key])]
    if len(mapped) != len(set(mapped)) or any(
        n not in new for v in mapping.values() for n in v
    ):
        raise ValueError("Ambiguous or unknown mapping target")
    return dict(
        added=[n for n in new if n not in mapped],
        removed=[n for n in old if n not in mapping and n not in new],
        reordered=[n for n in mapped if n in new] != [n for n in new if n in mapped],
        mapped=mapping,
    )


def inputs(snap, u):
    clips = []
    for clip in [u["request"], *u.get("continuations", [])]:
        if not clip:
            continue
        normalized = dict(clip)
        for k in ("settings", "opening"):
            if s := clip.get(k):
                normalized[k] = dict(
                    s, image_refs=[snap["files"][p] for p in s["image_refs"]]
                )
                normalized[k].update(clip.get("audio_sha256", {}))
                if s.get("image_start"):
                    normalized[k]["image_start"] = snap["files"][s["image_start"]]
        clips.append(normalized)
    if clips:
        return fp(clips)
    finish = u["finish"]
    if "source" in finish:
        return snap["files"][str(source(snap, finish["source"]))]
    return fp(finish)


def fingerprints(snap, u, frames, samples, reviewer):
    finish = u["finish"]
    media = inputs(snap, u)

    def assets(x):
        if isinstance(x, list):
            return [assets(v) for v in x]
        if isinstance(x, dict):
            return {
                k: snap["files"].get(str(source(snap, v)), v)
                if k in ("file", "reference_audio", "image") and isinstance(v, str)
                else assets(v)
                for k, v in x.items()
            }
        return x

    track = snap.get("soundtrack")
    master = [snap["files"][track["path"]], samples] if track else None
    speech = assets(finish.get("dialogue"))
    audio = fp(
        [
            master,
            speech,
            assets(finish.get("effects")),
            assets(finish.get("music")),
            finish.get("mix"),
            media if finish.get("mix", {}).get("native") else None,
        ]
    )
    if u.get("steps"):
        audio = fp([audio, u["steps"]])
    visual = u.get("visual", {})
    picture = fp(
        [
            media,
            finish.get("output"),
            visual if visual.get("policy", "report") != "report" else None,
            u.get("singing"),
            master if u.get("singing") else None,
            finish.get("lip_sync"),
            speech
            if finish.get("lip_sync", {}).get("mode") in ("native", "post")
            else None,
        ]
    )
    assembly = fp(
        [
            snap["source"],
            u["id"],
            frames,
            samples,
            u["transition"],
            picture,
            audio,
            snap.get("canvas"),
        ]
    )
    return dict(
        media=media,
        picture=picture,
        audio=audio,
        assembly=assembly,
        qa=fp([assembly, u.get("expected"), finish.get("qa"), visual, reviewer]),
    )


def baseline(doc):
    return fp({k: v for k, v in doc.items() if k not in ("decisions", "baseline")})


def build(args):
    snap = plan(args.scenario)
    new = {s["id"]: s for s in read(snap["source"])["scenes"]}
    takes = {}
    primary, prior, entries = parent(args.parent_run)
    before = {s["id"]: s for s in script(primary, prior)["scenes"]}
    masters = inventory(primary, prior, entries, takes)
    parents = [primary]
    for run in dict.fromkeys(args.parent):
        if run == args.parent_run:
            continue
        ref, old, entries = parent(run)
        script(ref, old)
        inventory(ref, old, entries, takes)
        parents.append(ref)
    scenes = {}
    actions = {}
    for value in args.map_scene:
        a, b = value.split("=", 1)
        if a in scenes:
            raise ValueError("Duplicate scene mapping")
        scenes[a] = [b]
    for value in args.map_action:
        key, targets = value.split("=", 1)
        scene, action = key.split(":", 1)
        if scene not in new or action in actions.setdefault(scene, {}):
            raise ValueError("Invalid action mapping")
        actions[scene][action] = targets.split(",")
    changes = compare(list(before), list(new), scenes)
    changes["actions"] = {}
    unresolved = []
    if changes["added"] and changes["removed"]:
        unresolved.append("Possible scene rename. Use --map-scene OLD=NEW")
    reverse = {v[0]: k for k, v in scenes.items()}
    old_units = {u["id"]: u for u in prior["units"]}
    fps = snap.get("fps", 24)
    first = snap["units"][0]
    if "fps" not in snap and not first["request"]:
        fps = first["finish"].get("output", {}).get("fps") or (
            info(source(snap, first["finish"]["source"]))[1]
            if "source" in first["finish"]
            else 25
        )
    rate = snap.get("soundtrack", {}).get("rate", 48000)
    rows = []
    for u in snap["units"]:
        scene = u["id"]
        old_id = reverse.get(scene, scene)
        old = (
            old_units.get(old_id) if old_id not in scenes or scene in reverse else None
        )
        candidate = masters.get(old_id) if old else None
        start = u.get("start_frame", 0)
        frames = [start, start + u.get("frames", round(u["duration_seconds"] * fps))]
        if frames[1] <= start:
            raise ValueError("Empty frame range")
        samples = u.get("samples", [round(n * rate / fps) for n in frames])
        events = list(beats(new[scene], u["duration_seconds"]))
        for i, event in enumerate(events):
            if i == len(events) - 1:
                event["seconds"][1] = u["duration_seconds"]
            event["frames"] = [start + round(t * fps) for t in event["seconds"]]
            event["samples"] = [samples[0] + round(t * rate) for t in event["seconds"]]
            if i == len(events) - 1:
                event["samples"][1] = samples[1]
        old_ids = [a["id"] for a in before[old_id].get("actions", [])] if old else []
        diff = compare(old_ids, [a["id"] for a in events], actions.get(scene, {}))
        changes["actions"][scene] = diff
        split = False
        if old and diff["added"]:
            # An old ID can survive on just the first fragment of a split.
            unchanged = {a["id"] for a in events} - set(actions.get(scene, {}))
            for earlier in beats(before[old_id], old["duration_seconds"]):
                if earlier["id"] in unchanged:
                    left, right = earlier["seconds"]
                    split |= any(
                        a["id"] in diff["added"]
                        and left < a["seconds"][1]
                        and right > a["seconds"][0]
                        for a in events
                    )
        if diff["added"] and (diff["removed"] or split):
            unresolved.append(
                f"{scene}: map renamed or split actions with --map-action SCENE:OLD=NEW[,NEW]"
            )
        keys = fingerprints(snap, u, frames, samples, args.reviewer)
        if u["previous_frame"] and old:
            previous = rows[-1]["scene"]
            keys["predecessor_changed"] = old["depends_on"] != [
                reverse.get(previous, previous)
            ]
        selected = {}
        reason = "new scene" if not old else "generation inputs changed"
        if old is not None and inputs(prior, old) == keys["media"]:
            if not candidate or not takes[candidate]["verified"]:
                unresolved.append(
                    f"{scene}: missing verified master, explicitly select picture"
                )
            else:
                selected["picture"] = candidate
                reason = "matching master"
                if (
                    u["finish"].get("mix", {}).get("native")
                    and "native" in takes[candidate]["components"]
                    and "soundtrack" not in snap
                ):
                    selected["native"] = candidate
                oldframes = [
                    old.get("start_frame", 0),
                    old.get("start_frame", 0)
                    + old.get(
                        "frames", round(old["duration_seconds"] * prior.get("fps", fps))
                    ),
                ]
                prior_keys = fingerprints(
                    prior,
                    old,
                    oldframes,
                    old.get(
                        "samples",
                        [round(n * 48000 / prior.get("fps", fps)) for n in oldframes],
                    ),
                    "1",
                )
                changed = [k for k in prior_keys if keys[k] != prior_keys[k]]
                keys["picture_changed"] = "picture" in changed
                if (
                    not {"picture", "audio"}.intersection(changed)
                    and prior["files"] == snap["files"]
                    and old["finish"] == u["finish"]
                ):
                    takes[candidate]["evidence"]["matching_finish"] = True
                if changed:
                    reason += ", refresh " + ", ".join(changed)
        rows.append(
            dict(
                scene=scene,
                frames=frames,
                samples=samples,
                actions=events,
                dialogue=new[scene].get("dialogue", []),
                previous=candidate,
                selected=selected,
                reason=reason,
                fingerprints=keys,
            )
        )
    doc = dict(
        version=1,
        scenario=snap["source"],
        scenario_sha256=snap["scenario_sha256"],
        plan_sha256=fp(snap),
        parents=parents,
        tools=dict(versions(), reviewer=args.reviewer),
        mapping=dict(scenes=scenes, actions=actions),
        takes=takes,
        timeline=rows,
        fps=fps,
        rate=rate,
        changes=changes,
        unresolved=unresolved,
        decisions=[],
    )
    doc["baseline"] = baseline(doc)
    return doc, snap
