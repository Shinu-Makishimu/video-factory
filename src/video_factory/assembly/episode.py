"""Normalize cuts independently, then mux once on a continuous sample clock."""

from pathlib import Path

from video_factory.audio.master import interval, pcm_hash
from video_factory.postprocessing import media
from video_factory.qa import qa
from video_factory.storage import read, write


def normalize(folder, src, frames, fps, width, height, native):
    _, _, _, _, audio = media.info(src)
    args = ["-i", src]
    if native and not audio:
        args += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
    if native:
        args += [
            "-map",
            "0:a:0" if audio else "1:a:0",
            "-af",
            f"aresample=48000,apad,atrim=end_sample={round(frames * 48000 / fps)},asetpts=N/SR/TB",
            "-ac",
            2,
            "-c:a",
            "pcm_s16le",
        ]
    else:
        args += ["-an"]
    return media.ff(
        folder / "cut.mov",
        *args,
        "-map",
        "0:v:0",
        "-vf",
        f"fps={fps},scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,tpad=stop_mode=clone:stop=1,trim=end_frame={frames},setpts=N/({fps}*TB)",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-crf",
        16,
        "-bf",
        0,
        "-video_track_timescale",
        fps,
    )


def mux(folder, cuts, units, fps, wav):
    lines = ["ffconcat version 1.0"]
    for cut, unit in zip(cuts, units, strict=True):
        name = cut.resolve().as_posix().replace("'", "'\\''")
        lines.extend([f"file '{name}'", f"duration {unit['frames'] / fps:.12f}"])
    listing = folder / "cuts.ffconcat"
    listing.write_text("\n".join(lines) + "\n", encoding="utf8")
    args = (
        ["-i", wav, "-map", "1:a:0", "-c:a", "alac"]
        if wav
        else ["-map", "0:a:0", "-c:a", "aac", "-b:a", "192k"]
    )
    return media.ff(
        folder / "final.mp4",
        "-f",
        "concat",
        "-safe",
        0,
        "-i",
        listing,
        *args,
        "-map",
        "0:v:0",
        "-c:v",
        "copy",
        "-movflags",
        "+faststart",
    )


def assemble(cache, shared, snapshot, outputs):
    units = snapshot["units"]
    fps = snapshot["fps"]
    master = snapshot.get("soundtrack")
    wav = None
    if master:
        audio = Path(master["path"])
        wav = cache.stage(
            "master",
            [audio, master],
            lambda tmp: interval(tmp, audio, master["start"], master["end"]),
        )
    _, _, width, height, _ = media.info(outputs[0])
    width, height = snapshot.get("canvas", (width, height))
    cuts = []
    for src, unit in zip(outputs, units, strict=True):
        params = [src, unit["frames"], fps, width, height, not master]
        cut = shared.stage("cut", params, lambda tmp: normalize(tmp, *params))
        if int(media.probe(cut)[1]["nb_frames"]) != unit["frames"]:
            raise ValueError(f"Frame mismatch in {unit['id']}")
        cuts.append(cut)
    final = cache.stage(
        "episode", [cuts, wav, fps], lambda tmp: mux(tmp, cuts, units, fps, wav)
    )
    frames = sum(u["frames"] for u in units)
    expected = [frames / fps, fps, width, height, True]
    report = cache.stage(
        "episode_qa", [final, expected], lambda tmp: qa(tmp, final, expected, {})
    )
    checks = read(report)
    if (
        checks["frames"] != frames
        or max(abs(checks[k]) for k in ("offset", "drift")) > 1 / fps
    ):
        raise ValueError("Episode timing mismatch")
    checksum = pcm_hash(wav) if wav else None
    if wav and pcm_hash(final) != checksum:
        raise ValueError("Decoded soundtrack mismatch")
    manifest = cache.root.parent / "episode.json"
    write(
        manifest,
        dict(cuts=list(map(str, cuts)), master_pcm24=checksum, stages=cache.results),
    )
    return dict(final=str(final), qa=str(report), manifest=str(manifest))
