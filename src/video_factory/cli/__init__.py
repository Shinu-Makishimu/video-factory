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
    for name in ["validate", "plan", "render", "migrate", "doctor"]:
        p = subs.add_parser(name)
        p.add_argument("scenario", type=Path, nargs="?" if name == "doctor" else None)
        if name == "migrate":
            p.add_argument("target", type=Path)
    subs.add_parser("status")
    for name in ["resume", "rerender"]:
        p = subs.add_parser(name)
        p.add_argument("run_id")
        if name == "rerender":
            p.add_argument("--scene", required=True)
    args = parser.parse_args(argv)
    cmd = args.command
    try:
        if cmd == "doctor":
            result = doctor(args.scenario)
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
        elif cmd == "render":
            result = execute(args.scenario)
        else:
            result = execute(run_id=args.run_id, scene=getattr(args, "scene", None))
        print(json.dumps(result, indent=2))
        return int(cmd == "doctor" and not result["ready"])
    except Exception as exc:
        print(json.dumps(dict(command=cmd, errors=errors(exc))), file=sys.stderr)
        return 1
