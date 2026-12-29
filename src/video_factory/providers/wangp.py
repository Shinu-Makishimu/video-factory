"""Shared-filesystem WanGP client. Never resend an ambiguous submission."""

import asyncio
import shutil
import uuid
from datetime import timedelta
from pathlib import Path

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from video_factory.storage import digest, read, write

from . import UncertainJob
from .h3 import AUDIO_GUIDES, PROFILE, check_resolved, preflight, validate_timing
from .server import ensure_server, session


async def rpc(endpoint, name=None, **arguments):
    async with streamablehttp_client(endpoint, timeout=15, sse_read_timeout=86400) as (
        r,
        w,
        _,
    ):
        async with ClientSession(
            r, w, read_timeout_seconds=timedelta(hours=24)
        ) as session:
            await session.initialize()
            if not name:
                return [tool.name for tool in (await session.list_tools()).tools]
            reply = await session.call_tool(name, arguments)
            if reply.isError or not reply.structuredContent:
                raise RuntimeError(f"{name}: {reply.content}")
            return reply.structuredContent


def missing_weights(config):
    if "wan" not in config:
        return ["wan directory unconfigured"]
    root = config["wan"] / "ckpts"
    patterns = [
        "MiniMax-H3-Ref2VA-pruned*.safetensors",
        "minimax_h3_ref2va_pdd_8step_heads*.safetensors",
        "MiniMax-H3-audio_vae*.safetensors",
    ]
    return [
        pattern
        for pattern in patterns
        if not any(p.stat().st_size for p in root.glob(pattern))
    ]


def copy_once(source, target):
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        with source.open("rb") as src, target.open("xb") as dst:
            shutil.copyfileobj(src, dst)
    if digest(source) != digest(target):
        raise RuntimeError(f"Artifact mismatch: {target}")


def refused(record):
    """Recognize a finished job that reported failure. Anything else is ambiguous."""
    data = record.get("result") or {}
    return (
        record["status"] in ("returned", "failed")
        and (data.get("result") or {}).get("success") is False
        and data.get("done") is not False
        and not data.get("waiting_timed_out")
    )


class WanGP:
    def __init__(self, config):
        self.config = config

    def call(self, name, **kwargs):
        ensure_server(self.config, rpc)
        return asyncio.run(rpc(self.config["endpoint"], name, **kwargs))

    def stage(self, name):
        path = Path(name)
        root = self.config["outputs"]
        dest = root / "factory-inputs" / (digest(path) + path.suffix.lower())
        copy_once(path, dest)
        return "@outputs/" + dest.relative_to(root).as_posix()

    def lost(self, record):
        """A job dies with its server. Ours could only start on a port that was free."""
        if record["status"] != "submitted" or not record.get("server"):
            return False
        ensure_server(self.config, rpc)
        return session(self.config["endpoint"]) not in (None, record["server"])

    def submit(self, kind, settings, folder, mode):
        root = self.config["outputs"]
        log = folder / (kind + ".json")
        target = folder / ("raw.mp4" if kind == "video" else "opening.png")
        if log.exists() and refused(record := read(log)):
            # The provider finished this job without output, so a new one is safe.
            log.replace(log.with_name(f"{kind}-failed-{uuid.uuid4().hex[:10]}.json"))
        if log.exists() and self.lost(record := read(log)):
            log.replace(log.with_name(f"{kind}-lost-{uuid.uuid4().hex[:10]}.json"))
        if log.exists():
            if record["status"] == "submitted":
                raise UncertainJob(
                    f"Uncertain job. Reconcile {log} with provider before retry"
                )
            if record["status"] == "saved":
                if digest(target) != record["sha256"]:
                    raise RuntimeError(f"Changed master {target}")
                return target
        else:
            if kind == "image":
                opening = dict(PROFILE["opening"])
                if not settings.get("image_refs"):
                    opening["task"] = "gen_image"
                template = self.call("wangp_templates", **opening)["settings"]
                settings = {**template, **settings}
            settings["image_refs"] = [self.stage(x) for x in settings["image_refs"]]
            for key in ("image_start", "image_end", *AUDIO_GUIDES):
                if settings.get(key):
                    settings[key] = self.stage(settings[key])
            if mode == "ripple":
                settings["video_guide"] = self.stage(settings["video_guide"])
            report = self.call("wangp_validate", settings=settings, detail="full")
            if not report.get("valid") or report.get("queue", {}).get("total_count", 0):
                raise ValueError(f"WanGP refused or busy: {report}")
            if mode == "ripple":
                tasks = report.get("tasks", [])
                if len(tasks) != 1:
                    raise ValueError("Expected one Ripple task")
                task = tasks[0]
                for key, value in settings.items():
                    if (
                        key not in ("video_guide", "image_refs")
                        and task.get("settings", {}).get(key) != value
                    ):
                        raise ValueError("Unverified Ripple setting " + key)
                if (
                    len(
                        [
                            x
                            for x in task.get("inputs", [])
                            if x.get("role") == "video_guide"
                        ]
                    )
                    != 1
                ):
                    raise ValueError("Unresolved Ripple guide")
            elif kind == "video":
                preflight(report, settings, mode, root)
            record = dict(
                status="submitted",
                request_id="factory-" + uuid.uuid4().hex,
                settings=settings,
            )
            if name := session(self.config.get("endpoint")):
                record["server"] = name
            write(log, record)
            try:
                reply = self.call(
                    "wangp_generate",
                    settings=settings,
                    request_id=record["request_id"],
                    wait=True,
                )
            except Exception as exc:
                raise UncertainJob(
                    f"Uncertain job. Reconcile {log} with provider before retry"
                ) from exc
            record.update(status="returned", result=reply)
            write(log, record)
        data = record["result"]
        if refused(record):
            record.update(status="failed")
            write(log, record)
            raise RuntimeError(
                f"WanGP job failed: {data['result'].get('errors')}. Resume to retry, see {log}"
            )
        result = data.get("result") or {}
        matches = [
            x
            for x in result.get("gallery_items", [])
            if x.get("task_id", "").startswith("mcp_" + data["job_id"] + "_")
            and x.get("media_type") == kind
            and (kind != "video" or x.get("role") == "final")
        ]
        if not result.get("success") or len(matches) != 1:
            raise UncertainJob(f"Failed or ambiguous output: inspect {log}")
        src = (root / matches[0]["path"].removeprefix("@outputs/")).resolve()
        if not src.is_relative_to(root):
            raise ValueError("Output outside shared root")
        copy_once(src, target)
        record.update(status="saved", sha256=digest(target))
        write(log, record)
        return target

    def generate(self, request, folder):
        settings = dict(request["settings"], overrides=self.config.get("overrides", ""))
        validate_timing(settings, request["mode"])
        missing = missing_weights(self.config)
        if missing or settings["model_type"] not in self.config.get("installed", []):
            raise RuntimeError(
                f"Verify installed H3 weights and installed list. Missing {missing}"
            )
        if not self.config["outputs"].is_dir():
            raise ValueError("Configure existing shared outputs directory")
        if request["opening"]:
            if "qwen_image" not in self.config["installed"]:
                raise ValueError(
                    "Verify opening weights and add qwen_image to installed"
                )
            # Drafts and retakes must all start on the same generated picture.
            origin = Path(request.get("opening_folder", folder))
            image = self.submit("image", dict(request["opening"]), origin, None)
            if origin != folder:
                copy_once(origin / "image.json", folder / "image.json")
                copy_once(image, folder / "opening.png")
            settings["image_start"] = str(image)
        check_resolved(request, settings)
        return self.submit("video", settings, folder, request["mode"])
