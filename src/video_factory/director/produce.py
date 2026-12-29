"""Take a direction file to a finished film."""

import re
import shutil
from pathlib import Path

from video_factory.generation import execute
from video_factory.planner import plan
from video_factory.postprocessing import fingerprint, media
from video_factory.providers.server import render_server
from video_factory.providers.wangp import WanGP
from video_factory.storage import environment, exclusive, write

from . import cast_pictures, levels, lint, orders, portraits, scenario
from .document import FPS, RATE, SIZES
from .storyboard import storyboard
from .voices import voices

STAGES = ("lint", "storyboard", "scenario", "film")
LOUDNESS = -16
PORTRAIT = (768, 1024)
MUSIC_MODEL = "ace_step_v1_5_turbo_lm_1_7b"


def slug(title):
    return re.sub(r"[^\w-]+", "-", title).strip("-")[:60] or "film"


def placements(shots, units):
    """Use the assembly cut list. A single take starts at frame zero."""
    result = []
    for shot, unit in zip(shots, units, strict=True):
        start = unit.get("start_frame", 0) * (RATE // FPS)
        for offset, effect in shot["effects"]:
            sample = start + offset
            result.append(dict(shot=shot["id"], film_time=sample / RATE, **effect))
    return result


def score(doc, film, folder, effects=(), foley=()):
    """Level the assembled film. Lay one continuous music bed under it if asked."""
    music = doc.get("music", {})
    seconds, _, _, _, audio = media.info(Path(film))
    tracks = [
        dict(
            provider="file",
            file=e["file"],
            start=e["film_time"],
            end=seconds,
            volume=10 ** (e.get("gain_db", 0) / 20),
            **{k: e[k] for k in ("fade_in", "fade_out", "pan", "muffled") if k in e},
        )
        for e in effects
    ] + [{k: v for k, v in f.items() if k not in ("shot", "beat")} for f in foley]
    track = dict(enabled=True, fade_out=music.get("fade_out", 1.5))
    if "file" in music:
        track.update(provider="file", file=music["file"])
    elif music:
        track.update(
            provider="wangp",
            model=MUSIC_MODEL,
            prompt=music["prompt"],
            instrumental=True,
            duration=seconds,
            seed=doc["seed"],
        )
    job = folder / "score.json"
    write(
        job,
        dict(
            version=4,
            title=doc["title"],
            duration_seconds=seconds,
            scenes=[
                dict(
                    id="score",
                    duration_seconds=seconds,
                    finish=dict(
                        source=str(film),
                        mix=dict(
                            native=int(bool(audio)),
                            music=music.get("level", 0.18),
                            lufs=LOUDNESS,
                        ),
                        **({"effects": tracks} if tracks else {}),
                        **({"music": track} if music else {}),
                    ),
                )
            ],
        ),
    )
    return execute(job)["final"]


def failed_checks(state, first):
    """Report failed visual checks on the selected takes, including preferences."""
    result = {}
    for scene in state.get("scenes", [state]):
        rows = scene.get("semantic", {}).get("results", [])
        if failed := [row for row in rows if not row["passed"]]:
            result[scene.get("id", first)] = failed
    return result


def direct(path, until="film", out=None, takes=4, retries=2, provider=None):
    if until not in STAGES or not 1 <= takes <= 8 or not 0 <= retries <= 3:
        raise ValueError("Invalid stage, takes or retries")
    doc, shots, keyframes, notes = lint(path)
    config = environment()
    root = config["runs"]
    folder = (
        root
        / "productions"
        / f"{slug(doc['title'])}-{fingerprint(str(Path(path).resolve()))[:8]}"
    )
    result = dict(
        folder=str(folder),
        title=doc["title"],
        seconds=round(sum(s["frames"] for s in shots) / FPS, 2),
        shots=[
            dict(
                id=s["id"],
                seconds=round(s["frames"] / FPS, 2),
                continued=s["continued"],
            )
            for s in shots
        ],
        keyframes=list(keyframes),
        notes=notes,
    )
    if until == "lint":
        return result
    if "outputs" not in config and provider is None:
        raise ValueError("Configure WanGP outputs")
    with exclusive(config.get("lock", root / "factory.lock")), render_server():
        # The designer runs in its own process, so it goes before the WanGP server.
        samples = voices(doc, root / "voices", config) if until != "storyboard" else {}
        painter = provider or WanGP(config)
        drawn, faces = storyboard(
            painter,
            portraits(doc, shots),
            PORTRAIT,
            doc["seed"],
            takes,
            root / "keyframes",
            folder / "cast",
            config,
        )
        doc = cast_pictures(doc, drawn)
        frames, rows = storyboard(
            painter,
            orders(doc, shots),
            SIZES[doc.get("format", "16:9")],
            doc["seed"],
            takes,
            root / "keyframes",
            folder,
            config,
        )
    result.update(
        storyboard=str(folder / "storyboard.jpg"),
        weak_keyframes={
            r["id"]: r["unavailable"] or [a for a in r["answers"] if not a["passed"]]
            for r in [*faces, *rows]
            if r["unavailable"] or any(r["failed"])
        },
    )
    if until == "storyboard":
        return result
    recordings = {}
    for name, sample in samples.items():
        local = folder / "voices" / (name + Path(sample).suffix.lower())
        local.parent.mkdir(exist_ok=True)
        shutil.copyfile(sample, local)
        recordings[name] = "voices/" + local.name
    target = folder / "scenario.json"
    write(target, scenario(doc, shots, frames, recordings))
    snapshot = plan(target)
    result["scenario"] = str(target)
    if until == "scenario":
        return result
    state = execute(
        target, provider=provider, continuity_policy="strict", retries=retries
    )
    film = state.get("final") or state["review_export"]
    result.update(
        run_id=state["run_id"],
        status=state["status"],
        weak_shots=state.get("blocking_scenes", []),
        failed_checks=failed_checks(state, shots[0]["id"]),
        speech_cleaned=[
            s["id"]
            for s in state.get("scenes", [state] if "sound_first" in state else [])
            if any(a.get("cleaned") for a in s.get("attempts", []))
            or s.get("speech", {}).get("removed")
        ],
    )
    recordings = {
        s.get("id", shots[0]["id"]): s["sound_first"]
        for s in state.get("scenes", [state])
        if "sound_first" in s
    }
    if recordings:
        result["sound_first"] = recordings
    # Raising a film of bare room tone would only amplify its noise.
    effects = placements(shots, snapshot["units"])
    result["effects"] = effects
    spoken = any("say" in b for s in shots for b in s["beats"])
    sounds, muted = [], []
    if media.info(Path(film))[4]:
        parts = levels.segments(shots, snapshot["units"])
        rows, speech = levels.measure(levels.samples(film), parts)
        muted = levels.mute(rows, speech) if spoken else []
        sounds = levels.foley(rows, doc, muted)
        if spoken:
            film, result["levels"] = levels.balance(film, parts, folder, doc["seed"])
    result["foley"] = sounds
    result["mute_beats"] = [
        dict(shot=m["shot"], beat=m["number"])
        for m in muted
        if not any((f["shot"], f["beat"]) == (m["shot"], m["number"]) for f in sounds)
    ]
    if effects or sounds or "music" in doc or spoken:
        film = score(doc, film, folder, effects, sounds)
    result["film"] = str(film)
    if out:
        out = Path(out)
        out.mkdir(parents=True, exist_ok=True)
        name = f"{slug(doc['title'])}-{state['run_id'][:8]}"
        result["film"] = str(shutil.copyfile(film, out / (name + ".mp4")))
        shutil.copyfile(folder / "storyboard.jpg", out / (name + ".jpg"))
    write(folder / "report.json", result)
    return result
