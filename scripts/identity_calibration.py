"""Compare expected and swapped portraits without writing production files."""

import argparse
import json
from pathlib import Path

from video_factory.director.document import MATCH
from video_factory.director.storyboard import grade
from video_factory.storage import digest, environment, read


def legacy_cast(folder):
    """Older boards only recorded frame IDs. Recover visible cast from the compiler."""
    path = folder / "scenario.json"
    if not path.exists():
        return {}
    doc = read(path)
    result = {}
    prefix = "Characters in view: "
    for scene in doc["scenes"]:
        names = scene.get("cast", [])
        for line in scene.get("constraints", []):
            if line.startswith(prefix):
                names = line[len(prefix) :].split(", ")
                break
        instructions = {
            r["asset"]: r["description"].partition(", ")[2]
            for r in scene.get("references", [])
            if r["role"] == "character"
        }
        refs = {}
        for name in names:
            assets = doc["characters"].get(name, {}).get("reference_assets")
            if assets:
                match = instructions.get(assets[0], "")
                refs[name] = dict(
                    picture=str(folder / doc["assets"][assets[0]]),
                    match="" if match == MATCH else match,
                )
        result[scene["id"]] = refs
    return result


def samples(root):
    for board in sorted(root.resolve().glob("*/storyboard.json")):
        legacy = None
        for row in read(board):
            if row["id"].startswith("set.") or not row["id"].endswith(
                (".start", ".end")
            ):
                continue
            refs = row.get("identities")
            if refs is None:
                if legacy is None:
                    legacy = legacy_cast(board.parent)
                refs = legacy.get(row["id"].rsplit(".", 1)[0], {})
            yield (
                board.parent / row["path"],
                {
                    name: dict(ref, picture=str(board.parent / ref["picture"]))
                    for name, ref in refs.items()
                },
            )


def calibrate(root, config):
    frames = list(samples(root))
    hashes = {}
    pool = {}
    missing = 0
    for _, refs in frames:
        for name, ref in refs.items():
            path = ref["picture"]
            if path not in hashes and Path(path).is_file():
                hashes[path] = digest(path)
                pool.setdefault(hashes[path], (name, ref))
    right = swapped = hits = alarms = unavailable = 0
    errors = set()
    for index, (frame, refs) in enumerate(frames):
        present = {hashes.get(r["picture"]) for r in refs.values()}
        # Never use a second character in this frame as a negative control.
        others = [
            r
            for key, (name, r) in pool.items()
            if name not in refs and key not in present
        ]
        cases = [
            (False, ref)
            for ref in refs.values()
            if frame.is_file() and ref["picture"] in hashes
        ]
        missing += len(refs) - len(cases)
        if cases and others:
            cases.append((True, others[index % len(others)]))
        for swap, ref in cases:
            answers, error = grade(frame, [], config, {"candidate": ref})
            if error:
                unavailable += 1
                errors.add(error)
            elif swap:
                swapped += 1
                hits += not answers[0]["passed"]
            else:
                right += 1
                alarms += not answers[0]["passed"]
    return dict(
        model=config.get("vision_model"),
        frames=len(frames),
        without_portraits=sum(not refs for _, refs in frames),
        missing=missing,
        unavailable=unavailable,
        errors=sorted(errors),
        right=right,
        false_alarms=alarms,
        false_alarm_rate=alarms / right if right else None,
        swapped=swapped,
        hits=hits,
        hit_rate=hits / swapped if swapped else None,
    )


if __name__ == "__main__":
    config = environment()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--productions", type=Path, default=config["runs"] / "productions"
    )
    print(json.dumps(calibrate(parser.parse_args().productions, config), indent=2))
