"""Film one direction with several seeds and count the takes each shot needed."""

import argparse
import json
from collections import Counter
from pathlib import Path

from video_factory.director import load
from video_factory.director.produce import direct
from video_factory.storage import environment, read, write


def reasons(attempt):
    """Name what rejected a take."""
    if attempt["eligible"]:
        return []
    if attempt.get("errors"):
        return ["error"]
    blocking = [
        r["check"]
        for r in attempt["report"]["incidents"]
        if r["severity"] == "blocking"
    ]
    review = attempt.get("semantic") or {}
    lost = [
        a["ask"]
        for a in review.get("results", [])
        if not a["passed"] and a["weight"] == "must"
    ]
    heard = attempt.get("speech") or {}
    if heard.get("unavailable"):
        lost.append("speech not checked")
    elif heard and not heard["passed"]:
        lost.append("speech")
    return blocking + lost or ["technical"]


def summary(states):
    rows = [scene for state in states for scene in state["scenes"]]
    takes = [scene["attempts"] for scene in rows if scene.get("attempts")]
    return dict(
        films=len(states),
        shots=len(takes),
        first_take=sum(t[0]["eligible"] for t in takes),
        accepted=sum(any(a["eligible"] for a in t) for t in takes),
        takes=sum(not a.get("cleaned") for t in takes for a in t),
        speech_cleaned=sum(bool(a.get("cleaned")) for t in takes for a in t),
        rejected_by=dict(Counter(r for t in takes for a in t for r in reasons(a))),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("direction", type=Path)
    parser.add_argument("--seeds", type=int, default=3)
    parser.add_argument("--retries", type=int, default=2)
    args = parser.parse_args()
    runs = environment()["runs"]
    base = load(args.direction)
    films = []
    states = []
    for i in range(args.seeds):
        seed = base["seed"] + 1000 * i
        name = f"{args.direction.stem}-{seed}"
        file = runs / "stability" / (name + ".json")
        write(file, dict(base, seed=seed, title=name))
        result = direct(file, retries=args.retries)
        films.append(
            dict(
                seed=seed, film=result["film"], weak_keyframes=result["weak_keyframes"]
            )
        )
        states.append(read(runs / result["run_id"] / "status.json"))
        report = dict(summary(states), results=films)
        write(runs / "stability" / (args.direction.stem + "-report.json"), report)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
