"""JSON on stdout, structured diagnostics on stderr."""

import argparse
import asyncio
import json
import subprocess
import sys
import tempfile
from importlib.metadata import version
from pathlib import Path

from video_factory.configuration import check
from video_factory.configuration.migrate import migrate
from video_factory.generation import errors, execute
from video_factory.planner import plan
from video_factory.providers.local import verify_workers
from video_factory.providers.wangp import PROFILE, missing_weights, rpc
from video_factory.storage import environment, read


def doctor(path):
    config = environment()
    result = {}

    def probe(name, fn):
        try:
            result[name] = fn()
        except Exception as exc:
            result[name] = {"errors": errors(exc)}

    def output(p):
        with tempfile.TemporaryFile(dir=p) as f:
            f.write(b"test")
        return "writable"

    def command(*args):
        return subprocess.check_output(
            args, text=True, timeout=10, stderr=subprocess.STDOUT
        ).splitlines()[0]

    def connection():
        async def inspect():
            tools = await asyncio.wait_for(rpc(config["endpoint"]), timeout=10)
            missing = {"wangp_generate", "wangp_validate", "wangp_templates"} - set(
                tools
            )
            if missing:
                raise ValueError(f"Missing tools {missing}")
            return "MCP tools available"

        return asyncio.run(inspect())

    result["python"] = sys.version
    for package in ["jsonschema", "numpy", "pillow", "fonttools", "mcp"]:
        probe(package, lambda: version(package))
    for tool in ["ffmpeg", "ffprobe"]:
        probe(tool, lambda: command(tool, "-version"))
    probe(
        "gpu",
        lambda: command(
            "nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"
        ),
    )
    config["runs"].mkdir(parents=True, exist_ok=True)
    probe("runs", lambda: output(config["runs"]))
    probe("shared_outputs", lambda: output(config["outputs"]))
    probe("provider", connection)
    result["profile"] = PROFILE["generation"]
    result["missing_weights"] = missing_weights(config)
    result["declared_installed"] = config.get("installed", [])
    if path:

        def scenario():
            units = plan(path)["units"]
            for item in units:
                verify_workers(config, item["models"])
                if (
                    item["request"]
                    and item["request"]["opening"]
                    and "qwen_image" not in config.get("installed", [])
                ):
                    raise ValueError("Check Qwen Image weights and declare qwen_image")
            return len(units)

        probe("scenario", scenario)
    result["ready"] = (
        not any(isinstance(x, dict) and "errors" in x for x in result.values())
        and not result["missing_weights"]
        and PROFILE["generation"]["model"] in result["declared_installed"]
    )
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(prog="video-factory")
    subs = parser.add_subparsers(dest="command", required=True)
    from video_factory.revisions import commands, dispatch

    revision_commands = commands(subs)
    for name in ["validate", "plan", "render", "migrate", "doctor"]:
        p = subs.add_parser(name)
        p.add_argument("scenario", type=Path, nargs="?" if name == "doctor" else None)
        if name == "render":
            p.add_argument("--hybrid", type=Path, metavar="CONFIG")
            p.add_argument("--fresh", action="store_true")
            p.add_argument("--continuity", choices=["report", "strict"])
            p.add_argument("--retries", type=int, default=1)
            p.add_argument("--temporal", choices=["report", "preview"])
        if name == "migrate":
            p.add_argument("target", type=Path)
    direct_parser = subs.add_parser("direct", help="Turn a direction file into a film")
    direct_parser.add_argument("direction", type=Path)
    direct_parser.add_argument(
        "--until", choices=["lint", "storyboard", "scenario", "film"], default="film"
    )
    direct_parser.add_argument("--out", type=Path, help="Folder for the finished film")
    direct_parser.add_argument("--takes", type=int, default=4, help="per keyframe")
    direct_parser.add_argument("--retries", type=int, default=2, help="per shot")
    hybrid_parser = subs.add_parser("hybrid")
    hybrid_parser.add_argument("run_id")
    hybrid_parser.add_argument("--config", type=Path, required=True)
    hybrid_parser.add_argument("--report-only", action="store_true")
    export_parser = subs.add_parser("export-aac")
    export_parser.add_argument("source", type=Path)
    export_parser.add_argument("output", type=Path)
    audit_parser = subs.add_parser("audit-speech")
    audit_parser.add_argument("run_id")
    audit_parser.add_argument("--model", type=Path, required=True)
    audit_parser.add_argument("--language")
    repair_parser = subs.add_parser("repair")
    repair_parser.add_argument("run_id")
    repair_parser.add_argument(
        "--policy", choices=["report", "preview"], default="report"
    )
    repair_parser.add_argument("--budget", type=int, default=1800, help="seconds")
    repair_parser.add_argument("--limit", type=int, default=8)
    review = subs.add_parser("review-repair")
    review.add_argument("run_id")
    review.add_argument("key")
    review.add_argument("--choose", choices=["A", "B", "neither"])
    review.add_argument("--note")
    subs.add_parser("status")
    visual = subs.add_parser("audit-visual")
    visual.add_argument("run_id")
    visual.add_argument("--output-dir", help="Private offline HTML review outside runs")
    revisit = subs.add_parser("revisit")
    revisit.add_argument("run_id")
    revisit.add_argument("--continuity", choices=["report", "strict"], default="report")
    revisit.add_argument("--retries", type=int, default=1)
    for name in ["resume", "rerender"]:
        p = subs.add_parser(name)
        p.add_argument("run_id")
        p.add_argument("--temporal", choices=["report", "preview"])
        if name == "rerender":
            p.add_argument("--scene", required=True)
    args = parser.parse_args(argv)
    cmd = args.command
    try:
        if cmd in revision_commands:
            result = dispatch(args)
        elif cmd == "direct":
            from video_factory.director.produce import direct

            result = direct(
                args.direction, args.until, args.out, args.takes, args.retries
            )
        elif cmd == "doctor":
            result = doctor(args.scenario)
        elif cmd == "audit-visual":
            from video_factory.qa.continuity import audit

            result = audit(args.run_id, args.output_dir)
        elif cmd == "export-aac":
            from video_factory.qa.hybrid import export_aac

            result = export_aac(args.source, args.output)
        elif cmd == "hybrid":
            from video_factory.qa.hybrid import hybrid

            result = hybrid(args.run_id, args.config, args.report_only)
        elif cmd == "audit-speech":
            from video_factory.qa.speech import audit

            result = audit(args.run_id, args.model, args.language)
        elif cmd == "status":
            result = [
                read(p) for p in sorted(environment()["runs"].glob("*/status.json"))
            ]
        elif cmd == "migrate":
            doc = migrate(args.scenario, args.target)
            check(doc)
            args.target.parent.mkdir(parents=True, exist_ok=True)
            with args.target.open("x", encoding="utf8") as f:
                json.dump(doc, f, indent=2, ensure_ascii=False)
            result = dict(written=str(args.target), next="validate")
        elif cmd in ("plan", "validate"):
            result = plan(args.scenario)
            if cmd == "validate":
                result = dict(valid=True, scenes=len(result["units"]), scope="offline")
        elif cmd == "review-repair":
            from video_factory.assembly.review import review_repair

            result = review_repair(args.run_id, args.key, args.choose, args.note)
        elif cmd == "repair":
            from video_factory.postprocessing.temporal import repair

            result = repair(args.run_id, args.policy, args.budget, args.limit)
        elif cmd == "render":
            if args.hybrid:
                from video_factory.qa.hybrid import preflight

                preflight(args.hybrid, args.scenario)
            result = execute(
                args.scenario,
                fresh=args.fresh,
                continuity_policy=args.continuity,
                retries=args.retries,
            )
        elif cmd == "revisit":
            result = execute(
                run_id=args.run_id,
                revisit=True,
                continuity_policy=args.continuity,
                retries=args.retries,
            )
        else:
            result = execute(run_id=args.run_id, scene=getattr(args, "scene", None))
        if isinstance(result, dict) and result.get("status") == "blocked":
            print(json.dumps(result, indent=2))
            return 2
        if getattr(args, "hybrid", None):
            from video_factory.qa.hybrid import hybrid

            result["hybrid"] = hybrid(result["run_id"], args.hybrid)
        if getattr(args, "temporal", None):
            from video_factory.postprocessing.temporal import repair

            result["temporal"] = repair(result["run_id"], args.temporal)
        print(json.dumps(result, indent=2))
        return int(cmd == "doctor" and not result["ready"])
    except Exception as exc:
        print(json.dumps(dict(command=cmd, errors=errors(exc))), file=sys.stderr)
        return 1
