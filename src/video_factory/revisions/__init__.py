"""Private revision CLI. Only apply-revision may execute a plan."""

from pathlib import Path

import jsonschema

from video_factory.generation import exclusive
from video_factory.planner import plan
from video_factory.postprocessing import fingerprint
from video_factory.storage import DATA, environment, read, write

from .decisions import catalog, state
from .inventory import parent, versions
from .planning import baseline, build


def commands(subs):
    names = ["revise", "takes", "select", "lock", "unlock", "approve", "apply-revision"]
    p = subs.add_parser("revise")
    p.add_argument("parent_run")
    p.add_argument("scenario", type=Path)
    for arg in ("parent", "map-scene", "map-action"):
        p.add_argument("--" + arg, action="append", default=[])
    p.add_argument("--reviewer", default="1")
    output = p.add_mutually_exclusive_group(required=True)
    output.add_argument("--dry-run", action="store_true")
    output.add_argument("--output", type=Path)
    for cmd in names[1:]:
        p = subs.add_parser(cmd)
        p.add_argument("revision", type=Path)
        if cmd == "apply-revision":
            p.add_argument("--allow-provider", action="store_true")
            continue
        p.add_argument("--scene", required=cmd != "takes")
        if cmd == "takes":
            continue
        p.add_argument(
            "--note" if cmd == "approve" else "--reason", dest="reason", required=True
        )
        if cmd == "approve":
            continue
        p.add_argument("--component", required=True)
        p.add_argument("--action")
        if cmd == "lock":
            p.add_argument("--range", type=float, nargs=2)
        if cmd == "select":
            group = p.add_mutually_exclusive_group(required=True)
            group.add_argument("--take")
            group.add_argument("--file", type=Path)
            p.add_argument("--donor")
            p.add_argument("--interval", type=float, nargs=2)
    return names


def validate(doc):
    jsonschema.Draft202012Validator(
        read(DATA / "schemas/revision.v1.schema.json")
    ).validate(doc)
    if baseline(doc) != doc["baseline"]:
        raise ValueError("Revision baseline changed. Rebuild from parents")


def check(doc):
    validate(doc)
    snap = plan(doc["scenario"])
    if (
        fingerprint(snap) != doc["plan_sha256"]
        or doc["scenario_sha256"] != snap["scenario_sha256"]
    ):
        raise ValueError("Updated scenario or input changed")
    if any(doc["tools"].get(k) != v for k, v in versions().items()):
        raise ValueError("Tool versions changed")
    for ref in doc["parents"]:
        if parent(ref["run"])[0] != ref:
            raise ValueError("Parent plan or status changed")
    return snap


def dispatch(args):
    config = environment()
    if args.command == "revise":
        doc, snap = build(args)
        validate(doc)
        report = state(doc, snap)
        if args.output:
            with exclusive(config.get("lock", config["runs"] / "factory.lock")):
                if args.output.exists() or args.output.resolve().is_relative_to(
                    config["runs"]
                ):
                    raise ValueError("Use a new private revision file outside runs")
                write(args.output, doc)
        return report
    if args.command == "takes":
        doc = read(args.revision)
        validate(doc)
        report = state(doc, check(doc))
        scenes = [
            r for r in report["timeline"] if not args.scene or r["scene"] == args.scene
        ]
        if not scenes:
            raise ValueError("Unknown scene")
        ids = {r["scene"] for r in scenes}
        ids.update(k for k, v in doc["mapping"]["scenes"].items() if v[0] in ids)
        return dict(
            report,
            timeline=scenes,
            takes={
                k: dict(
                    v,
                    available=Path(v["path"]).is_file(),
                    native_type="mixed" if "native" in v["components"] else None,
                )
                for k, v in catalog(doc).items()
                if not args.scene or v["scene"] in ids
            },
            decisions=doc["decisions"],
        )
    with exclusive(config.get("lock", config["runs"] / "factory.lock")):
        doc = read(args.revision)
        snap = check(doc)
        if args.command == "apply-revision":
            from .execution import apply

            before = len(doc["decisions"])
            result = apply(doc, snap, state(doc, snap), args.allow_provider)
            if len(doc["decisions"]) != before:
                validate(doc)
                write(args.revision, doc)
            return result
        report = state(doc, snap, args)
        validate(doc)
        write(args.revision, doc)
        return report
