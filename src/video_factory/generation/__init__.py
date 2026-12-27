"""Serialize work and persist input fingerprints before calling a provider."""

import os
import re
import uuid
from contextlib import contextmanager
from pathlib import Path

from video_factory import assembly, postprocessing
from video_factory.assembly.episode import assemble
from video_factory.audio.master import interval
from video_factory.planner import plan
from video_factory.postprocessing.repair import review
from video_factory.postprocessing.singing import perform
from video_factory.providers import Provider, UncertainJob
from video_factory.providers.local import verify_workers
from video_factory.providers.server import render_server
from video_factory.providers.wangp import WanGP
from video_factory.qa import continuity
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
    if "keep_frames" not in unit["request"]:
        raw = provider.generate(unit["request"], folder)
        assembly.validate_master(raw, unit["request"])
        return raw
    clips = [unit["request"], *unit.get("continuations", [])]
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
    assembly.validate_master(
        joined, dict(settings=expected, native_audio=clips[0]["native_audio"])
    )
    return joined


def render_unit(snapshot, folder, provider, unit, outputs, shared, cache):
    finish = dict(unit["finish"])
    request = unit["request"]
    if request:
        if unit["previous_frame"]:
            previous = outputs[-1]
            index = int(postprocessing.media.probe(previous)[1]["nb_frames"]) - 1
            frame = shared.stage(
                "boundary",
                [digest(previous), index],
                lambda tmp: assembly.last_frame(tmp, previous, index),
            )
            request = dict(
                request, settings=dict(request["settings"], image_start=str(frame))
            )
        refs = request["settings"]["image_refs"] + [request["settings"]["image_start"]]
        identity = [
            unit["id"],
            request,
            unit.get("continuations"),
            *([unit["expected"]] if "expected" in unit else []),
            [digest(p) for p in refs if p],
            cache.version,
            cache.versions,
            environment().get("overrides", ""),
            snapshot.get("variants", {}).get(unit["id"]),
        ]
        key = postprocessing.fingerprint(identity)
        work = folder.parent / "scene-cache" / key
        work.mkdir(parents=True, exist_ok=True)
        receipt = work / "master.json"
        if receipt.exists():
            saved = read(receipt)
            raw = Path(saved["path"])
            if digest(raw) != saved["sha256"]:
                raise ValueError("Changed scene master")
        else:
            raw = generate_scene(provider, dict(unit, request=request), work)
            write(receipt, dict(path=str(raw), sha256=digest(raw)))
        finish["source"] = str(raw)
    variant = snapshot.get("variants", {}).get(unit["id"])
    scope = postprocessing.fingerprint(
        [snapshot["source"], unit["id"], finish, variant]
    )
    scene_root = folder.parent / "scene-cache" / scope
    scene_root.mkdir(parents=True, exist_ok=True)
    result = postprocessing.run(
        snapshot["source"], scene_root / "stages", document=finish
    )
    src = Path(result["final"])
    if "soundtrack" in snapshot:
        audio = Path(snapshot["soundtrack"]["path"])
        samples = unit["samples"]
        local = postprocessing.Cache(scene_root / "singing")
        wav = local.stage(
            "interval", [audio, samples], lambda tmp: interval(tmp, audio, *samples)
        )
        result["interval"] = str(wav)
    if lip := unit.get("singing"):
        src = local.stage(
            "singing",
            [digest(src), wav, lip],
            lambda tmp: perform(tmp, src, wav, lip),
        )
        result["performance"] = str(src)
        warning = src.parent / "warning.json"
        if warning.exists():
            result.setdefault("alignment", []).append(read(warning))
    predecessor = (
        outputs[-1]
        if unit["previous_frame"] and not unit.get("expected", {}).get("changes")
        else None
    )
    src = review(shared, unit, src, result, predecessor)
    return src, dict(id=unit["id"], master=finish.get("source"), **result)


def guarded(snapshot, unit, render, prior, state, log):
    policy = snapshot["continuity"]
    attempts = []
    receipt = log.parent / "attempts" / f"{snapshot['units'].index(unit)}.json"
    original = None
    for attempt in range(policy["limit"] + 1):
        current = continuity.alternative(unit, attempt) if attempt else unit
        state["attempt"] = attempt
        write(log, state)
        try:
            src, entry = render(current, attempt)
            report, tail = continuity.assess(
                current, entry, src, prior, snapshot.get("fps")
            )
        except Exception as exc:
            if not attempt:
                raise
            # A failed sample must not discard the finished original.
            attempts.append(
                dict(
                    attempt=attempt,
                    seed=current["request"]["settings"]["seed"],
                    path=None,
                    qa=None,
                    visual=None,
                    report=None,
                    eligible=False,
                    errors=errors(exc),
                )
            )
            write(receipt, attempts)
            if isinstance(exc, UncertainJob):
                # The provider may still be working. Never send another sample.
                break
            continue
        entry["continuity"] = report
        accepted = (
            continuity.eligible(original, entry) if attempt else not report["blocked"]
        )
        attempts.append(
            dict(
                attempt=attempt,
                seed=current["request"]["settings"]["seed"]
                if current["request"]
                else None,
                path=str(src),
                qa=entry["qa"],
                visual=entry.get("visual_qa"),
                report=report,
                eligible=accepted,
            )
        )
        write(receipt, attempts)
        if attempt == 0:
            original = entry
            selected = src, entry, tail
            if not report["blocked"] or not unit["request"]:
                break
        elif accepted:
            selected = src, entry, tail
            break
    src, entry, tail = selected
    entry["attempts"] = attempts
    return src, entry, tail


def episode(snapshot, folder, provider, state, log):
    cache = postprocessing.Cache(folder / "stages")
    shared = postprocessing.Cache(folder.parent / "scene-cache" / "stages")
    outputs = []
    prior = None
    state["scenes"] = []
    for unit in snapshot["units"]:
        state["scene"] = unit["id"]
        write(log, state)

        def render(current, attempt):
            return render_unit(
                snapshot, folder, provider, current, outputs, shared, cache
            )

        if "continuity" in snapshot:
            src, entry, prior = guarded(snapshot, unit, render, prior, state, log)
        else:
            src, entry = render(unit, 0)
        outputs.append(src)
        state["scenes"].append(entry)
        write(log, state)
    return assemble(cache, shared, snapshot, outputs)


def execute(
    path=None,
    run_id=None,
    scene=None,
    provider: Provider | None = None,
    *,
    fresh=False,
    continuity_policy=None,
    retries=1,
    revisit=False,
):
    config = environment()
    root = config["runs"]
    with exclusive(config.get("lock", root / "factory.lock")), render_server():
        variants = {}
        policy = None
        if continuity_policy not in (None, "report", "strict") or not 0 <= retries <= 3:
            raise ValueError("Invalid continuity policy or retry budget")
        if revisit and (not run_id or not continuity_policy):
            raise ValueError("Revisit requires run and continuity policy")
        if run_id:
            if not re.fullmatch("[a-f0-9]{32}", run_id):
                raise ValueError("Invalid run ID")
            folder = root / run_id
            snapshot = read(folder / "plan.json")
            path = snapshot["source"]
            variants = snapshot.pop("variants", {})
            policy = snapshot.pop("continuity", None)
            baseline = snapshot.pop("baseline", None)
            if plan(path) != snapshot:
                raise ValueError("Inputs changed. Start a new render.")
            if revisit:
                prior = read(folder / "status.json")
                if prior["status"] not in ("completed", "blocked"):
                    raise ValueError("Revisit requires a finished run")
                if "fps" not in snapshot and prior.get("master"):
                    baseline = {k: prior[k] for k in ("master", "sha256")}
                policy = None
                run_id = None
            if scene:
                if scene not in {u["id"] for u in snapshot["units"]}:
                    raise ValueError("Unknown scene")
                variants[scene] = uuid.uuid4().hex
                baseline = None
                run_id = None
            if baseline and not fresh:
                snapshot["baseline"] = baseline
        else:
            snapshot = plan(path)
        if continuity_policy:
            policy = dict(
                mode=continuity_policy,
                limit=retries if continuity_policy == "strict" else 0,
            )
        if policy:
            snapshot["continuity"] = policy
        if fresh:
            variants = {u["id"]: uuid.uuid4().hex for u in snapshot["units"]}
        if variants:
            snapshot["variants"] = variants
        if not run_id:
            run_id = uuid.uuid4().hex
            folder = root / run_id
            folder.mkdir(parents=True)
            write(folder / "plan.json", snapshot)
        unit = snapshot["units"][0]
        state = dict(run_id=run_id, scene=unit["id"], status="running")
        log = folder / "status.json"
        write(log, state)
        try:
            if policy:
                state["reference_warnings"] = {
                    u["id"]: continuity.references(u) for u in snapshot["units"]
                }
                write(log, state)
            for item in snapshot["units"]:
                verify_workers(config, item["models"])
            if "fps" in snapshot:
                result = episode(
                    snapshot, folder, provider or WanGP(config), state, log
                )
            else:

                def single(current, attempt):
                    work = folder if not attempt else folder / f"retry-{attempt}"
                    work.mkdir(exist_ok=True)
                    finish = dict(current["finish"])
                    if current["request"]:
                        if not attempt and "baseline" in snapshot:
                            raw = Path(snapshot["baseline"]["master"])
                            if digest(raw) != snapshot["baseline"]["sha256"]:
                                raise ValueError("Changed prior master")
                        else:
                            raw = generate_scene(
                                provider or WanGP(config), current, work
                            )
                        finish["source"] = str(raw)
                        state.update(master=str(raw), sha256=digest(raw))
                        write(log, state)
                    entry = postprocessing.run(path, work / "stages", document=finish)
                    src = review(
                        postprocessing.Cache(work / "stages"),
                        current,
                        Path(entry["final"]),
                        entry,
                    )
                    if current["request"]:
                        entry.update(master=str(raw), sha256=digest(raw))
                    return src, entry

                if policy:
                    _, result, _ = guarded(snapshot, unit, single, None, state, log)
                else:
                    _, result = single(unit, 0)
            if any(digest(p) != h for p, h in snapshot["files"].items()):
                raise ValueError("Input checksum changed during render")
            qa = read(result["qa"])
            if (
                abs(qa["seconds"] - snapshot["duration_seconds"])
                > 1 / qa["fps"] + 0.002
            ):
                raise ValueError("Export duration mismatch")
            warnings = qa["flags"].copy()
            for entry in state.get("scenes", [result]):
                warnings.extend(entry.get("alignment", []))
                warnings.extend(entry.get("findings", []))
                if entry.get("unavailable"):
                    warnings.append(
                        dict(
                            unavailable=entry["unavailable"],
                            scene=entry.get("id", unit["id"]),
                        )
                    )
            state.update(status="completed", warnings=warnings, **result)
            if policy:
                blocked = [
                    e.get("id", unit["id"])
                    for e in state.get("scenes", [result])
                    if e["continuity"]["blocked"]
                ]
                state.update(blocking_scenes=blocked, approval="NEEDS_REVIEW")
                if blocked and policy["mode"] == "strict":
                    state["review_export"] = state.pop("final")
                    state["status"] = "blocked"
        except Exception as exc:
            state.update(status="failed", errors=errors(exc))
            raise RuntimeError(f"Run {run_id} failed") from exc
        finally:
            write(log, state)
        return state
