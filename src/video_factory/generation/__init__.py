"""Serialize work and persist input fingerprints before calling a provider."""

import logging
import re
import shutil
import uuid
from pathlib import Path

from video_factory import assembly, postprocessing
from video_factory.assembly.episode import assemble
from video_factory.audio.master import interval
from video_factory.director.restore import FILMED, RESTORE_VERSION, restore
from video_factory.generation import sound
from video_factory.planner import plan
from video_factory.postprocessing.repair import review
from video_factory.postprocessing.singing import perform
from video_factory.providers import Provider, UncertainJob
from video_factory.providers.h3 import AUDIO_GUIDES, check_resolved, without_pictures
from video_factory.providers.local import verify_workers
from video_factory.providers.server import render_server
from video_factory.providers.wangp import WanGP
from video_factory.qa import continuity, semantic, speech
from video_factory.storage import digest, environment, exclusive, read, write


def anchored(cache, frame, background):
    """Give a filmed frame the untouched background back that it started from."""

    def make(folder):
        target = folder / "anchored.png"
        if restore(background, frame, target, redrawn_above=FILMED) is None:
            # The set itself has changed. The filmed frame is the better start.
            shutil.copyfile(frame, target)
        return target

    key = [digest(frame), digest(background), RESTORE_VERSION]
    return cache.stage("anchored", key, make)


def errors(exc):
    if isinstance(exc, BaseExceptionGroup):
        return [str(exc), *[s for child in exc.exceptions for s in errors(child)]]
    parent = exc.__cause__ or exc.__context__
    return [str(exc) or type(exc).__name__, *(errors(parent) if parent else [])]


def boundary_image(cache, video, index=None):
    """Index decoded pixels separately from the source container and its metadata."""
    stream = postprocessing.media.probe(video)[1]
    if index is None:
        index = int(stream["nb_frames"]) - 1
    if not 0 <= index < int(stream["nb_frames"]):
        raise ValueError("Invalid retained boundary")
    frame = cache.stage(
        "boundary",
        [digest(video), index],
        lambda tmp: assembly.last_frame(tmp, video, index),
    )
    image = cache.stage(
        "decoded", [digest(frame)], lambda tmp: shutil.copyfile(frame, tmp / "last.png")
    )
    metadata = {
        k: v
        for k, v in stream.items()
        if k in ("width", "height", "avg_frame_rate", "pix_fmt", "sample_aspect_ratio")
        or k.startswith("crop_")
    }
    info = frame.parent / "retained.json"
    if not info.exists():
        write(
            info,
            dict(index=index, stream=metadata, image=str(image), sha256=digest(image)),
        )
    return image


def generate_scene(provider, unit, folder):
    def submit(clip, dest):
        if not clip.get("opening"):
            check_resolved(clip, clip["settings"])
        return provider.generate(clip, dest)

    if "keep_frames" not in unit["request"]:
        raw = submit(unit["request"], folder)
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
            frame = boundary_image(cache, video, index)
            clip = dict(clip, settings=dict(clip["settings"], image_start=str(frame)))
        raw = submit(clip, dest)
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


def media_key(unit, request, cache, variant):
    def resolved(clip):
        data = dict(clip)
        for field in ("settings", "opening"):
            if value := clip.get(field):
                data[field] = dict(
                    value, image_refs=[digest(p) for p in value["image_refs"]]
                )
                for key in ("image_start", "image_end", *AUDIO_GUIDES):
                    if value.get(key):
                        data[field][key] = digest(value[key])
        return data

    return postprocessing.fingerprint(
        [
            [resolved(c) for c in [request, *unit.get("continuations", [])]],
            cache.version,
            cache.versions,
            environment().get("overrides", ""),
            variant,
        ]
    )


def preceding(snapshot, unit, outputs):
    """Return the finished scene this one goes on from."""
    if "previous_scene" not in unit:
        return outputs[-1]
    return outputs[[u["id"] for u in snapshot["units"]].index(unit["previous_scene"])]


def render_unit(
    snapshot,
    folder,
    provider,
    unit,
    outputs,
    shared,
    cache,
    *,
    master=None,
    native=None,
):
    finish = dict(unit["finish"])
    request = unit["request"]
    source_hash = None
    recording = None
    if master:
        finish["source"] = str(master)
    elif request:
        if unit["previous_frame"]:
            previous = preceding(snapshot, unit, outputs)
            frame = boundary_image(shared, previous)
            if "background" in unit:
                frame = anchored(shared, frame, unit["background"])
            request = dict(
                request, settings=dict(request["settings"], image_start=str(frame))
            )
        if options := request.get("sound_first"):
            base = dict(
                request, settings=dict(request["settings"], seed=options["seed"])
            )
            variant = snapshot.get("variants", {}).get(unit["id"])
            key = postprocessing.fingerprint(
                [
                    media_key(unit, base, cache, variant),
                    unit["id"],
                    unit["dialogue"],
                    unit["actions"],
                    sound.resolution(request["settings"]["resolution"]),
                ]
            )
            drafts = folder.parent / "scene-cache" / key / "drafts"
            if request["opening"]:
                request = dict(request, opening_folder=str(drafts))
            recording = sound.choose(provider, request, unit, shared, drafts)
            request = sound.bind(request, recording)
        if unit.get("without_portraits"):
            request = without_pictures(request)
        refs = request["settings"]["image_refs"] + [request["settings"]["image_start"]]
        legacy_request = request
        if unit["previous_frame"]:
            original = shared.results["boundary"]["path"]
            legacy_request = dict(
                request, settings=dict(request["settings"], image_start=original)
            )
        identity = [
            unit["id"],
            legacy_request,
            unit.get("continuations"),
            *([unit["expected"]] if "expected" in unit else []),
            [digest(p) for p in refs if p],
            cache.version,
            cache.versions,
            environment().get("overrides", ""),
            snapshot.get("variants", {}).get(unit["id"]),
        ]
        key = media_key(unit, request, cache, identity[-1])
        work = folder.parent / "scene-cache" / key
        work.mkdir(parents=True, exist_ok=True)
        receipt = work / "master.json"
        legacy = (
            folder.parent
            / "scene-cache"
            / postprocessing.fingerprint(identity)
            / "master.json"
        )
        if not receipt.exists() and legacy.exists():
            old = read(legacy)
            if digest(old["path"]) != old["sha256"]:
                raise ValueError("Changed legacy master")
            write(receipt, old)
        elif not receipt.exists() and legacy.parent.is_dir():
            # A 7.5 job may have been submitted before the cache migration.
            work = legacy.parent
        if receipt.exists():
            saved = read(receipt)
            raw = Path(saved["path"])
            source_hash = digest(raw)
            if source_hash != saved["sha256"]:
                raise ValueError("Changed scene master")
        else:
            raw = generate_scene(provider, dict(unit, request=request), work)
            source_hash = digest(raw)
            opening = request["settings"].get("image_start")
            write(
                receipt,
                dict(
                    path=str(raw),
                    sha256=source_hash,
                    media_key=key,
                    **({"sound_first": recording} if recording else {}),
                    opening_sha256=digest(opening) if opening else None,
                ),
            )
        finish["source"] = str(raw)
    variant = snapshot.get("variants", {}).get(unit["id"])
    if source_hash is None and finish.get("source"):
        source_hash = digest(finish["source"])
    scope = postprocessing.fingerprint([source_hash or finish, variant])
    scene_root = folder.parent / "scene-cache" / scope
    scene_root.mkdir(parents=True, exist_ok=True)
    result = postprocessing.run(
        snapshot["source"],
        scene_root / "stages",
        document=finish,
        native_source=native,
        steps=unit.get("steps"),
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
        preceding(snapshot, unit, outputs)
        if unit["previous_frame"] and not unit.get("expected", {}).get("changes")
        else None
    )
    src = review(shared, unit, src, result, predecessor)
    if recording:
        result["sound_first"] = recording
    return src, dict(id=unit["id"], master=finish.get("source"), **result)


def needs_checks(unit):
    return unit.get("checks") or unit.get("speech_check")


def kept(entry):
    return not entry.get("sound_first", {}).get("fallback", True)


def check_scene(src, unit, entry, cache, best=None):
    config = environment()
    reports = {}
    if unit.get("checks"):
        reports["semantic"] = semantic.inspect(src, unit["checks"], config, cache)
    visual = reports.get("semantic", {})
    # After a mandatory visual failure, speech can only affect fallback ranking.
    beaten = (
        best
        and visual.get("failed_must")
        and (visual["failed_must"], visual["failed_prefer"]) >= best
    )
    if kept(entry):
        reports["speech"] = sound.verify(
            entry["master"], unit["request"], entry["sound_first"]
        )
    elif unit.get("speech_check") and not visual.get("unavailable") and not beaten:
        reports["speech"] = speech.inspect(entry["master"], unit, config, cache)
    entry.update(reports)
    missing = {k: r["unavailable"] for k, r in reports.items() if r["unavailable"]}
    if missing:
        entry.setdefault("unavailable", {}).update(missing)
    return dict(
        failed_must=sum(r["failed_must"] for r in reports.values()),
        failed_prefer=sum(r["failed_prefer"] for r in reports.values()),
        unavailable=missing,
        reports=reports,
    )


def rescue(unit, render, current, attempt, take, prior, fps, cache):
    """Cut surplus words from a take that has no other fault."""
    try:
        found = speech.clean(
            take["master"],
            unit,
            environment(),
            cache,
            take["speech"]["isolate"],
            evidence=take["speech"],
        )
        if not found:
            return None
        path, removed = found
        src, entry = render(current, attempt, master=path)
        report, tail = continuity.assess(current, entry, src, prior, fps)
        entry["continuity"] = report
        if report["blocked"]:
            return None
        review = check_scene(src, unit, entry, cache, best=(0, 0))
    except Exception as exc:
        logging.warning("Speech of %s was not cleaned: %s", unit["id"], exc)
        return None
    if (
        review["failed_must"]
        or review["unavailable"]
        or not speech.exact(entry["speech"])
    ):
        return None
    if "sound_first" in take:
        entry["sound_first"] = take["sound_first"]
    entry["speech"]["removed"] = removed
    return src, entry, tail, review


def guarded(snapshot, unit, render, prior, state, log, cache=None):
    policy = snapshot["continuity"]
    attempts = []
    receipt = log.parent / "attempts" / f"{snapshot['units'].index(unit)}.json"
    original = None
    best = None
    # The fault lies in the portraits, so another seed alone would only gamble.
    pasted = False
    if needs_checks(unit) and cache is None:
        cache = postprocessing.Cache(log.parent / "stages")
    for attempt in range(policy["limit"] + 1):
        current = continuity.alternative(unit, attempt) if attempt else unit
        if pasted:
            current = dict(current, without_portraits=True)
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
        technical = (
            continuity.eligible(original, entry, bool(unit.get("speech_check")))
            if attempt
            else not report["blocked"]
        )
        review = None
        reports = {}
        if technical and not report["blocked"] and needs_checks(unit):
            review = check_scene(src, unit, entry, cache, best)
            reports = review["reports"]
        elif kept(entry):
            reports["speech"] = entry["speech"] = sound.verify(
                entry["master"], unit["request"], entry["sound_first"]
            )
        babbles = (
            review
            and not review["unavailable"]
            and not kept(entry)
            and (unit.get("dialogue") or reports.get("speech", {}).get("extra"))
            and review["failed_must"]
            and review["failed_must"]
            == review["reports"].get("speech", {}).get("failed_must")
        )
        if review and review["failed_must"]:
            report["blocked"] = True
        if unit.get("opening_shows_cast") and any(
            row.get("cause") == "portrait" and not row["passed"]
            for row in reports.get("semantic", {}).get("results", [])
        ):
            pasted = True
        accepted = (
            technical
            and not report["blocked"]
            and not (review and review["unavailable"])
        )
        attempts.append(
            dict(
                attempt=attempt,
                master=entry.get("master"),
                manifest=entry.get("manifest"),
                seed=current["request"]["settings"]["seed"]
                if current["request"]
                else None,
                path=str(src),
                qa=entry["qa"],
                visual=entry.get("visual_qa"),
                report=report,
                eligible=accepted,
                technical=technical,
                **(
                    {"without_portraits": True}
                    if "without_portraits" in current
                    else {}
                ),
                **reports,
            )
        )
        write(receipt, attempts)
        if attempt == 0:
            original = entry
            selected = src, entry, tail
        if review and review["unavailable"]:
            if attempt:
                selected[1].setdefault("unavailable", {}).update(review["unavailable"])
            break
        if accepted:
            selected = src, entry, tail
            break
        if review:
            score = review["failed_must"], review["failed_prefer"]
            if best is None or score < best:
                best = score
                selected = src, entry, tail
        if not unit["request"]:
            break
        spoken = reports.get("speech", {})
        if (
            review
            and kept(entry)
            and spoken.get("soundtrack", {}).get("passed")
            and review["failed_must"] == spoken.get("failed_must")
        ):
            # Every take gets this very recording, so a new picture cannot help.
            break
        # Cutting the surplus words is much cheaper than another take.
        if not babbles:
            continue
        entry["speech"]["isolate"] = {}
        saved = rescue(
            unit, render, current, attempt, entry, prior, snapshot.get("fps"), cache
        )
        if not saved:
            write(receipt, attempts)
            continue
        *selected, review = saved
        attempts.append(
            dict(
                attempt=attempt,
                cleaned=True,
                seed=current["request"]["settings"]["seed"],
                master=selected[1].get("master"),
                path=str(selected[0]),
                qa=selected[1]["qa"],
                visual=selected[1].get("visual_qa"),
                report=selected[1]["continuity"],
                eligible=True,
                **review["reports"],
            )
        )
        write(receipt, attempts)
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

        def render(current, attempt, master=None):
            return render_unit(
                snapshot,
                folder,
                provider,
                current,
                outputs,
                shared,
                cache,
                master=master,
            )

        if "continuity" in snapshot:
            src, entry, prior = guarded(
                snapshot, unit, render, prior, state, log, shared
            )
        else:
            src, entry = render(unit, 0)
            if needs_checks(unit):
                check_scene(src, unit, entry, shared)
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
                    if "sound_first" in prior:
                        baseline["sound_first"] = prior["sound_first"]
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
            (folder / "script.json").write_bytes(Path(path).read_bytes())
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

                def single(current, attempt, master=None):
                    baseline = (
                        snapshot.get("baseline") if not attempt and not master else None
                    )
                    if baseline:
                        master = Path(baseline["master"])
                        if digest(master) != baseline["sha256"]:
                            raise ValueError("Changed prior master")
                    if (current["request"] or {}).get("sound_first"):
                        src, entry = render_unit(
                            snapshot,
                            folder,
                            client,
                            current,
                            [],
                            checks_cache,
                            checks_cache,
                            master=master,
                        )
                        if (
                            baseline
                            and baseline.get("sound_first", {}).get("version")
                            == sound.VERSION
                        ):
                            entry["sound_first"] = baseline["sound_first"]
                        entry.update(sha256=digest(entry["master"]))
                        return src, entry
                    work = folder if not attempt else folder / f"retry-{attempt}"
                    work.mkdir(exist_ok=True)
                    finish = dict(current["finish"])
                    if current["request"]:
                        raw = master or generate_scene(client, current, work)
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

                client = provider or WanGP(config)
                checks_cache = (
                    postprocessing.Cache(root / "scene-cache" / "stages")
                    if needs_checks(unit)
                    else None
                )
                if policy:
                    _, result, _ = guarded(
                        snapshot, unit, single, None, state, log, checks_cache
                    )
                else:
                    src, result = single(unit, 0)
                    if needs_checks(unit):
                        check_scene(src, unit, result, checks_cache)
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
                for key in ("semantic", "speech"):
                    checks = entry.get(key)
                    if checks and (checks["failed_must"] or checks["failed_prefer"]):
                        warnings.append(
                            {"scene": entry.get("id", unit["id"]), key: checks}
                        )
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
