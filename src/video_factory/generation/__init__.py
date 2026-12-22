"""Serialize work and persist input fingerprints before calling a provider."""

import os
import re
import uuid
from contextlib import contextmanager

from video_factory import assembly, postprocessing
from video_factory.planner import plan
from video_factory.providers import Provider
from video_factory.providers.local import verify_workers
from video_factory.providers.wangp import WanGP
from video_factory.storage import digest, environment, read, write


@contextmanager
def exclusive(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as f:
        f.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def errors(exc):
    if isinstance(exc, BaseExceptionGroup):
        return [str(exc), *[s for child in exc.exceptions for s in errors(child)]]
    parent = exc.__cause__ or exc.__context__
    return [str(exc) or type(exc).__name__, *(errors(parent) if parent else [])]


def generate_scene(provider, unit, folder):
    if not unit.get("continuations"):
        raw = provider.generate(unit["request"], folder)
        assembly.validate_master(raw, unit["request"])
        return raw
    clips = [unit["request"], *unit["continuations"]]
    videos = []
    cache = postprocessing.Cache(folder / "stages")
    for i, clip in enumerate(clips):
        dest = folder / f"clip-{i + 1:03d}"
        dest.mkdir(exist_ok=True)
        if i:
            video = videos[-1]
            index = (
                clips[i - 1]["keep_frames"] - 1 + int(clips[i - 1]["previous_frame"])
            )
            frame = cache.stage(
                "boundary",
                [video, index],
                lambda tmp: assembly.last_frame(tmp, video, index),
            )
            clip = dict(clip, settings=dict(clip["settings"], image_start=str(frame)))
        raw = provider.generate(clip, dest)
        assembly.validate_master(raw, clip)
        videos.append(raw)
    joined = cache.stage(
        "assembly", [videos, clips], lambda tmp: assembly.join(tmp, videos, clips)
    )
    expected = dict(
        clips[0]["settings"], video_length=sum(c["keep_frames"] for c in clips)
    )
    assembly.validate_master(joined, dict(settings=expected, native_audio=True))
    return joined


def execute(path=None, run_id=None, scene=None, provider: Provider | None = None):
    config = environment()
    root = config["runs"]
    with exclusive(config.get("lock", root / "factory.lock")):
        if run_id:
            if not re.fullmatch("[a-f0-9]{32}", run_id):
                raise ValueError("Invalid run ID")
            folder = root / run_id
            snapshot = read(folder / "plan.json")
            path = snapshot["source"]
            if plan(path) != snapshot:
                raise ValueError("Inputs changed. Start a new render.")
            if scene:
                if assembly.single(snapshot)["id"] != scene:
                    raise ValueError("Unknown scene")
                run_id = None
        if not run_id:
            snapshot = plan(path)
            assembly.single(snapshot)
            run_id = uuid.uuid4().hex
            folder = root / run_id
            folder.mkdir(parents=True)
            write(folder / "plan.json", snapshot)
        unit = assembly.single(snapshot)
        state = dict(run_id=run_id, scene=unit["id"], status="running")
        log = folder / "status.json"
        write(log, state)
        try:
            verify_workers(config, unit["models"])
            finish = dict(unit["finish"])
            if unit["request"]:
                raw = generate_scene(provider or WanGP(config), unit, folder)
                finish["source"] = str(raw)
                state.update(master=str(raw), sha256=digest(raw))
                write(log, state)
            result = postprocessing.run(path, folder / "stages", document=finish)
            qa = read(result["qa"])
            if abs(qa["seconds"] - unit["duration_seconds"]) > 1 / qa["fps"] + 0.002:
                raise ValueError("Export duration mismatch")
            state.update(status="completed", warnings=qa["flags"], **result)
        except Exception as exc:
            state.update(status="failed", errors=errors(exc))
            raise RuntimeError(f"Run {run_id} failed") from exc
        finally:
            write(log, state)
        return state
