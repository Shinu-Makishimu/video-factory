"""Non-destructive native speech review and selective dialogue replacement."""

import os
import re
import subprocess
import uuid
from difflib import SequenceMatcher
from pathlib import Path

import numpy as np

from video_factory import postprocessing, storage
from video_factory.audio import QWEN_LANGUAGES, tts
from video_factory.planner import dialogue_slots
from video_factory.postprocessing import media
from video_factory.qa.speech_chain import dialogue_words, matches, words
from video_factory.storage import digest, read, write


def timeline(script, plan):
    scenes = script["scenes"]
    slots = []
    offset = 0
    for scene, unit in zip(scenes, plan["units"], strict=True):
        duration = unit["duration_seconds"]
        if (
            scene["id"] != unit["id"]
            or abs(scene["duration_seconds"] - duration) > 0.001
        ):
            raise ValueError("Speech script must match the cut order and durations")
        lines = list(dialogue_slots(scene))
        finished = scene.get("finish", {}).get("dialogue", [])
        if len(lines) != len(scene.get("dialogue", [])) or (lines and finished):
            raise ValueError(
                "Provide one timed action per line or a timed review script"
            )
        if finished:
            lines = [
                (t, t["start"], t["end"])
                for t in sorted(finished, key=lambda t: t["start"])
            ]
        unknown = not lines and not scene.get("actions")
        cursor = 0
        for line, start, end in lines + [(None, duration, duration)]:
            if not cursor <= start <= end <= duration + 0.00001:
                raise ValueError("Invalid speech bounds")
            while start - cursor > 0.00001:
                stop = min(start, cursor + 25)
                slots.append(
                    dict(scene=scene["id"], start=offset + cursor, end=offset + stop)
                )
                if unknown:
                    slots[-1]["unknown_script"] = True
                cursor = stop
            if line:
                if not line.get("text") or not 0 < end - start <= 30:
                    raise ValueError("Expected a timed line of at most 30 seconds")
                slots.append(
                    dict(
                        scene=scene["id"],
                        start=offset + start,
                        end=offset + end,
                        text=line["text"],
                        speaker=line["speaker"],
                        language=line.get("language", ""),
                        action=line.get("action_id"),
                        emotion=line.get("emotion"),
                    )
                )
            cursor = end
        offset += duration
    if not slots:
        raise ValueError("Empty speech timeline")
    return slots


def name_variants(config):
    variants = {}
    for name, forms in config.get("name_variants", {}).items():
        if len(words(name)) != 1 or not isinstance(forms, list):
            raise ValueError("Expected one name token and a list of variants")
        variants[words(name)[0]] = set()
        for form in forms:
            if not isinstance(form, str) or len(words(form)) != 1:
                raise ValueError("Each name variant must be one token")
            variants[words(name)[0]].add(words(form)[0])
    return variants


def hesitation_only(expected, heard):
    def clean(tokens):
        return [x for x in tokens if x not in {"uh", "um", "erm", "er"}]

    a, b = clean(expected), clean(heard)
    if a == b:
        return True
    # An abandoned pronoun before its contraction, e.g. "I ... uh ... I'm".
    return any(
        len(x) >= 2
        and x[0] == "i"
        and x[1] in {"im", "ive", "ill", "id"}
        and x[1:] == y
        for x, y in ((a, b), (b, a))
    )


def verified_prefix(obs, expected, variants):
    spans = obs["spans"]
    check = obs.get("tail_check")
    if not check or len(spans) < 2:
        return False
    start, end = spans[0]
    return (
        check["start"] == end
        and end - start >= 0.45
        and spans[1][0] - end >= 0.18
        and check["no_speech"] < 0.45
        and check["logprob"] > -1
        and matches(
            expected, dialogue_words(check["heard"], obs["expected_language"]), variants
        )
    )


def classify(slot, obs, variants=None):
    if slot.get("unknown_script"):
        return dict(**slot, **obs, issues=["unknown_script"], deferred="unknown_script")
    language = obs.get("expected_language", "")
    expected = dialogue_words(slot.get("text", ""), language)
    heard = dialogue_words(obs["heard"], language)
    issues = []
    deferred = None
    prefix = False
    confident = obs.get("no_speech", 1) < 0.45 and obs.get("logprob", -10) > -1
    voiced = sum(b - a for a, b in obs["spans"])
    if not expected:
        if voiced and heard:
            issues.append(
                "unexpected_speech"
                if confident and voiced >= 0.45
                else "uncertain_speech"
            )
        elif voiced >= 0.45:
            issues.append("uncertain_speech")
    else:
        if not matches(expected, heard, variants or {}):
            issues.append("text_mismatch" if heard else "missing_speech")
            if matches(
                expected,
                dialogue_words(obs.get("script_language_heard", ""), language),
                variants or {},
            ):
                deferred = "script_language_match"
            elif language == "en" and hesitation_only(expected, heard):
                deferred = "hesitation"
            elif len(heard) > len(expected) and matches(
                expected, heard[-len(expected) :], variants or {}
            ):
                extra = heard[: -len(expected)]
                if (
                    len(expected) >= 3
                    and len(set(extra)) >= 2
                    and confident
                    and obs.get("confidence", 0) >= 0.7
                    and obs.get("detected_language") == language
                    and verified_prefix(obs, expected, variants or {})
                ):
                    prefix = True
                else:
                    deferred = "unverified_prefix"
            elif (
                len(expected) == len(heard)
                and sum(a != b for a, b in zip(expected, heard)) == 1
            ) or SequenceMatcher(None, expected, heard, autojunk=False).ratio() >= 0.9:
                deferred = "minor_difference"
        if (
            obs["expected_language"]
            and obs.get("detected_language") != obs["expected_language"]
            and obs.get("confidence", 0) >= 0.7
        ):
            issues.append("wrong_language")
        if not confident or not voiced:
            issues.append("uncertain_speech")
        if not voiced:
            deferred = "no_vad_speech"
    if obs.get("boundary_review"):
        issues.append("cross_boundary_speech")
        if not prefix:
            deferred = "cross_boundary_speech"
    result = dict(**slot, **obs, issues=issues)
    if prefix:
        result["remove_prefix"] = obs["spans"][0]
    if deferred:
        result["deferred"] = deferred
    return result


def protect_performance(rows):
    """Don't erase a real line delivered early/late or a nonverbal reaction."""
    for i, row in enumerate(rows):
        heard = words(row["heard"])
        if (
            not row["issues"]
            or row.get("unknown_script")
            or (row.get("boundary_review") and not row.get("remove_prefix"))
        ):
            continue
        sounds = {
            "ha",
            "haha",
            "hahaha",
            "heh",
            "oh",
            "ah",
            "uh",
            "um",
            "mmm",
            "hmm",
            "hm",
            "ха",
            "ах",
            "хм",
            "эм",
        }
        if (heard and set(heard) <= sounds) or (
            row.get("text") and set(words(row["text"])) <= sounds
        ):
            row.setdefault("deferred", "reaction")
        for j in (i - 1, i + 1):
            if not 0 <= j < len(rows):
                continue
            neighbor = rows[j]
            expected = words(neighbor.get("text", ""))
            if not expected or not neighbor["issues"] or neighbor.get("unknown_script"):
                continue
            match = SequenceMatcher(
                None, expected, heard, autojunk=False
            ).find_longest_match()
            if match.size >= 2 or (
                match.size == 1
                and len(heard) == 1
                and heard[0] not in words(neighbor["heard"])
            ):
                row.setdefault("deferred", "possible_timing_shift")
                neighbor.setdefault("deferred", "possible_timing_shift")
        if "unexpected_speech" in row["issues"] and len(set(heard)) < 2:
            row.setdefault("deferred", "short_or_repeated")
    return rows


def worker(folder, name, cfg, source, output, **kwargs):
    path = folder / (name + ".json")
    job = dict(input=str(source), output=str(output), model=cfg["model"], **kwargs)
    if "device" in cfg:
        job["device"] = cfg["device"]
    write(path, job)
    env = dict(os.environ, PYTHONUTF8="1", HF_HUB_OFFLINE="1")
    if cfg.get("packages"):
        env["PYTHONPATH"] = cfg["packages"] + os.pathsep + env.get("PYTHONPATH", "")
    log_path = folder / (name + ".log")
    if cfg.get("packages") and not Path(cfg["packages"]).is_dir():
        raise ValueError(
            f"Hybrid packages directory missing: {cfg['packages']}. Install silero-vad in the worker environment or set packages."
        )
    with log_path.open("wb") as log:
        proc = subprocess.run(
            [cfg["python"], Path(__file__).with_name("speech_worker.py"), path],
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            timeout=3600,
        )
    if proc.returncode:
        detail = (
            log_path.read_text(encoding="utf8", errors="replace").strip().splitlines()
        )
        reason = detail[-1] if detail else f"exit {proc.returncode}"
        if "silero_vad" in reason:
            reason += ". Install silero-vad in the worker environment or set packages"
        raise RuntimeError(f"Hybrid {name} failed: {reason}. Log: {log_path}")


def inspect_audio(folder, name, cfg, source, slots):
    output = folder / (name + "-observations.json")
    variants = name_variants(cfg)
    worker(
        folder,
        name,
        cfg,
        source,
        output,
        slots=slots,
        variants={k: sorted(v) for k, v in variants.items()},
    )
    rows = [classify(s, o, variants) for s, o in zip(slots, read(output), strict=True)]
    protect_performance(rows)
    for row in rows:
        if "alignment" in row:
            row["slot_issues"] = row["issues"]
            row["issues"] = []
            row.pop("deferred", None)
            row.pop("remove_prefix", None)
            if row["alignment"].get("remove"):
                row["remove_prefix"] = row["alignment"]["remove"]
                row["issues"] = ["unexpected_speech"]
    write(folder / (name + "-report.json"), rows)
    return rows


def pcm(path):
    raw = subprocess.check_output(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-i",
            str(path),
            "-map",
            "0:a:0",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-f",
            "f32le",
            "-",
        ]
    )
    return np.frombuffer(raw, np.float32).reshape(-1, 2).copy()


def sync_mouths(folder, source, edits, mouths):
    """Only patch a specifically mapped actor and action, with a time-aligned guide."""
    from video_factory.postprocessing import patch

    for i, (row, take) in enumerate(edits):
        if take is None or not row.get("action"):
            continue
        spec = mouths.get(row["scene"], {}).get(row["action"])
        if not spec:
            continue
        if spec["speaker"] != row["speaker"]:
            raise ValueError("Mouth map does not match the speaker")
        roi = spec["roi"]
        if len(roi) != 4 or not all(type(v) is int and v >= 0 for v in roi):
            raise ValueError("Invalid mouth coordinates")
        dest = folder / f"mouth-{i}"
        dest.mkdir()
        delay = round((row["take_start"] - row["start"]) * 48000)
        guide = media.ff(
            dest / "aligned.wav",
            "-i",
            take,
            "-af",
            f"aresample=48000,adelay={delay}S:all=1",
        )
        source = patch(dest, source, guide, dict(row, roi=roi), spec)
        row["mouth_patched"] = True
    return source


def edit_bounds(row):
    if "alignment" in row and "remove_prefix" in row:
        start, end = row["remove_prefix"]
        return max(row["alignment"]["scene_start"], start - 0.08), end + 0.08
    if "remove_prefix" in row:
        start, end = row["remove_prefix"]
        return max(row["start"], start - 0.08), min(row["end"], end + 0.08)
    return row.get("listen_start", row["start"]), row.get("listen_end", row["end"])


def speech_gain(reference, line):
    """Match active 20 ms RMS levels while leaving space for the background."""

    def level(audio):
        sizes = np.arange(0, len(audio), 960)
        power = np.add.reduceat(np.mean(np.square(audio), axis=1), sizes) / np.minimum(
            960, len(audio) - sizes
        )
        active = power[power > power.max() * 0.01]
        return float(np.sqrt(np.mean(active))) if active.size else 0.0

    peak = float(np.max(np.abs(line)))
    native, generated = level(reference), level(line)
    if (
        min(native, generated, peak) < 0.0001
        or not np.isfinite([native, generated, peak]).all()
    ):
        raise ValueError("Empty or invalid voice reference or take")
    return min(native / generated, 0.90 / peak)


def remix(folder, source, bed, edits, duration, mouths):
    count = round(duration * 48000)
    mix = pcm(source)[:count]
    background = pcm(bed)
    if min(len(mix), len(background)) < count:
        raise ValueError("Short audio stream")
    mask = np.zeros(count, np.float32)
    for row, take in edits:
        a, b = [round(t * 48000) for t in edit_bounds(row)]
        # Preserve footsteps, room tone and effects outside the voice regions.
        spans = [row["remove_prefix"]] if "remove_prefix" in row else row["spans"]
        for left, right in spans:
            mask[
                max(a, round((left - 0.16) * 48000)) : min(
                    b, round((right + 0.16) * 48000)
                )
            ] = 1
        if take is not None:
            line = pcm(take)
            if not 0 < len(line) <= b - a:
                raise ValueError("Invalid replacement duration")
            # Keep the onset near the longest native utterance.
            onset, stop = max(row["spans"], key=lambda span: span[1] - span[0])
            native = slice(round(onset * 48000), round(stop * 48000))
            gain = speech_gain(mix[native] - background[native], line)
            row["gain_db"] = round(float(20 * np.log10(gain)), 2)
            pos = max(
                round(row["start"] * 48000),
                min(round(row["end"] * 48000) - len(line), round(onset * 48000)),
            )
            mask[max(a, pos - 1440) : min(b, pos + len(line) + 1440)] = 1
            row["take_start"] = pos / 48000
            background[pos : pos + len(line)] += line * gain
    # Fade only inside edited regions. Adjacent edits share one mask.
    edges = np.diff(np.pad(mask, (1, 1)))
    for a, b in zip(np.where(edges > 0)[0], np.where(edges < 0)[0], strict=True):
        fade = np.linspace(0, 1, min(1440, (b - a) // 2), endpoint=False)
        mask[a : a + len(fade)] = fade
        mask[b - len(fade) : b] = fade[::-1]
    mix += (np.clip(background[:count], -0.99, 0.99) - mix) * mask[:, None]
    raw = folder / "mix.f32"
    mix.tofile(raw)
    video = sync_mouths(folder, source, edits, mouths)
    return media.ff(
        folder / "preview.mp4",
        "-i",
        video,
        "-f",
        "f32le",
        "-ar",
        48000,
        "-ac",
        2,
        "-i",
        raw,
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-map",
        "0:s?",
        "-c",
        "copy",
        "-c:a",
        "alac",
    )


def propose(folder, cfg, rows):
    edits = []
    for i, row in enumerate(rows):
        issues = row["issues"]
        if not issues or "uncertain_speech" in issues or row.get("deferred"):
            continue
        if "unexpected_speech" in issues or "remove_prefix" in row:
            edits.append((row, None))
            continue
        if "text_mismatch" not in issues or not row["spans"]:
            row["deferred"] = "insufficient_speech_evidence"
            continue
        if sum(b - a for a, b in row["spans"]) < 0.45 or row.get("confidence", 0) < 0.5:
            row["deferred"] = "weak_recognition"
            continue
        profile = cfg.get("voices", {}).get(row["speaker"])
        if not profile:
            row["deferred"] = "no_voice_profile"
            continue
        if profile["provider"] not in (
            "qwen3_tts_base",
            "qwen3_tts_voicedesign",
            "vieneu",
        ):
            raise ValueError("Unknown speech provider")
        # Keep the speaker's voice but select the language of this particular line.
        language = row["expected_language"]
        if language:
            if profile["provider"] == "vieneu":
                if language != "vi":
                    row["deferred"] = "unsupported_voice_language"
                    continue
            else:
                if language not in QWEN_LANGUAGES:
                    row["deferred"] = "unsupported_voice_language"
                    continue
                profile = dict(profile, language=QWEN_LANGUAGES[language])
        line = dict(text=row["text"])
        if profile["provider"] == "qwen3_tts_voicedesign":
            line["emotion"] = row["emotion"]
        dest = folder / f"take-{i}"
        take = postprocessing.generate(dest, tts(profile, line))
        if media.length(take) > row["end"] - row["start"]:
            row["deferred"] = "take_too_long"
            continue
        edits.append((row, take))
    return edits


def assess_preview(rows, after, edits):
    edited = {row["start"] for row, _ in edits}
    regressions = []
    unresolved = []
    for old, new in zip(rows, after, strict=True):
        if (old["scene"], old["start"], old["end"]) != (
            new["scene"],
            new["start"],
            new["end"],
        ):
            raise ValueError("Incompatible preview timeline")
        changed_unedited = (
            old["start"] not in edited
            and new["issues"]
            and words(old["heard"]) != words(new["heard"])
        )
        if set(new["issues"]) - set(old["issues"]) or changed_unedited:
            regressions.append(old["start"])
        if old["start"] in edited and new["issues"]:
            unresolved.append(old["start"])
        elif old["start"] in edited and "alignment" in old and "alignment" not in new:
            unresolved.append(old["start"])
    return regressions, unresolved


def load_config(config, env, report_only=False):
    config = Path(config).resolve()
    cfg = read(config)
    if not isinstance(cfg, dict):
        raise ValueError("Hybrid settings must be a JSON object")
    name_variants(cfg)
    required = {"model"} if report_only else {"model", "weights", "yaml"}
    if missing := required - cfg.keys():
        raise ValueError(f"Missing hybrid config keys: {sorted(missing)}")

    def resolve_path(key, value):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Missing hybrid path: {key}")
        path = (config.parent / value).resolve()
        if not (path.is_dir() if key == "packages" else path.is_file()):
            raise ValueError(f"Invalid hybrid {key} path: {path}")
        return str(path)

    if "python" not in cfg:
        cfg["python"] = str(env.get("python", ""))
    for key in ("model", "weights", "yaml", "packages", "python", "script"):
        if key in cfg:
            cfg[key] = resolve_path(key, cfg[key])
    for profile in cfg.get("voices", {}).values():
        if "reference_audio" in profile:
            profile["reference_audio"] = resolve_path(
                "reference_audio", profile["reference_audio"]
            )
        if profile.get("provider") not in (
            "vieneu",
            "qwen3_tts_base",
            "qwen3_tts_voicedesign",
        ):
            raise ValueError("Unknown speech provider")
        tts(profile, dict(text="check"))
    return cfg


def preflight(config, scenario):
    cfg = load_config(config, storage.environment())
    doc = read(scenario)
    if "soundtrack" in doc:
        raise ValueError("Hybrid cannot replace a master soundtrack")
    timeline(read(cfg["script"]) if "script" in cfg else doc, dict(units=doc["scenes"]))


def mouth_review(row, take):
    spans = [row["remove_prefix"]] if "remove_prefix" in row else row["spans"]
    return dict(
        reason="check_lip_sync" if take else "possible_silent_mouth_motion",
        status="needs_review",
        intervals=spans,
    )


def export_aac(source, output):
    source, output = Path(source).resolve(), Path(output).resolve()
    if output.exists():
        raise FileExistsError(f"Output already exists: {output}")
    if output.suffix.lower() != ".mp4" or not media.info(source)[4]:
        raise ValueError("Expected video with audio and a new .mp4 destination")
    output.parent.mkdir(parents=True, exist_ok=True)
    media.ff(
        output,
        "-n",
        "-i",
        source,
        "-map",
        "0:v:0",
        "-map",
        "0:a:0",
        "-map",
        "0:s?",
        "-c",
        "copy",
        "-c:a",
        "aac",
        "-b:a",
        "256k",
        "-movflags",
        "+faststart",
    )

    def video_hash(path):
        return subprocess.check_output(
            [
                "ffmpeg",
                "-v",
                "error",
                "-i",
                str(path),
                "-map",
                "0:v:0",
                "-c",
                "copy",
                "-f",
                "hash",
                "-",
            ],
            text=True,
        ).strip()

    checksum = video_hash(source)
    if checksum != video_hash(output) or media.info(output)[4]["codec_name"] != "aac":
        raise ValueError("AAC export verification failed")
    return dict(output=str(output), video_hash=checksum, audio="aac")


def hybrid(run_id, config, report_only=False):
    from video_factory.generation import exclusive

    if not re.fullmatch("[a-f0-9]{32}", run_id):
        raise ValueError("Invalid run ID")
    env = storage.environment()
    root = env["runs"] / run_id
    plan = read(root / "plan.json")
    state = read(root / "status.json")
    if state["status"] != "completed" or "soundtrack" in plan:
        raise ValueError("Requires completed native audio without a master soundtrack")
    cfg = load_config(config, env, report_only)
    script = root / "script.json"
    if not script.exists():
        script = Path(plan["source"])
    if "script" in cfg:
        script = Path(cfg["script"])
    elif digest(script) != plan["scenario_sha256"]:
        raise ValueError("Original script changed")
    slots = timeline(read(script), plan)
    source = Path(state["final"]).resolve()
    duration = media.info(source)[0]
    if abs(duration - slots[-1]["end"]) > 0.05:
        raise ValueError("Script duration differs from assembled movie")
    folder = root / "hybrid" / uuid.uuid4().hex
    with exclusive(env.get("lock", env["runs"] / "factory.lock")):
        folder.mkdir(parents=True)
        write(
            folder / "inputs.json",
            dict(
                config=cfg,
                source=str(source),
                source_sha256=digest(source),
                script_sha256=digest(script),
            ),
        )
        rows = inspect_audio(folder, "before", cfg, source, slots)
        edits = [] if report_only else propose(folder, cfg, rows)
        final = source
        after = rows
        if edits:
            bed = folder / "background.wav"
            ranges = [edit_bounds(row) for row, _ in edits]
            worker(
                folder,
                "separate",
                cfg,
                source,
                bed,
                weights=cfg["weights"],
                yaml=cfg["yaml"],
                ranges=ranges,
            )
            final = remix(folder, source, bed, edits, duration, cfg.get("mouths", {}))
            if abs(media.info(final)[0] - duration) > 0.002:
                raise ValueError("Hybrid preview duration changed")
            after = inspect_audio(folder, "after", cfg, final, slots)
        write(folder / "before-report.json", rows)
        regressions, unresolved = assess_preview(rows, after, edits)
        result = dict(
            run_id=run_id,
            folder=str(folder),
            original=str(source),
            candidate=str(source if regressions or unresolved else final),
            preview=str(final) if edits else None,
            unresolved_edits=unresolved,
            regressions=regressions,
            report_only=report_only,
            before=sum(bool(r["issues"]) for r in rows),
            after=sum(bool(r["issues"]) for r in after),
            edits=[
                dict(
                    scene=r["scene"],
                    start=r["start"],
                    end=r["end"],
                    edit_bounds=list(edit_bounds(r)),
                    remove_prefix=r.get("remove_prefix"),
                    take=str(t) if t else None,
                    take_start=r.get("take_start"),
                    mouth_patched=r.get("mouth_patched", False),
                    mouth_review=mouth_review(r, t),
                )
                for r, t in edits
            ],
            needs_review=bool(edits or any(r["issues"] for r in after)),
        )
        write(folder / "result.json", result)
        return result
