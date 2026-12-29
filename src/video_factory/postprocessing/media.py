"""FFmpeg stages. All destinations belong to a new attempt."""

import json
import re
import subprocess
from fractions import Fraction
from math import isfinite

from . import subtitles


def ff(out, *args):
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-xerror", *map(str, args), str(out)],
        cwd=out.parent,
        check=True,
    )
    return out


def info(p, probed=None):
    d, v, data = probed or probe(p)
    a = next((x for x in data["streams"] if x["codec_type"] == "audio"), None)
    return (
        float(v.get("duration", d)),
        float(Fraction(v["avg_frame_rate"])),
        v["width"],
        v["height"],
        a,
    )


def length(p):
    return float(
        subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "csv=p=0",
                str(p),
            ]
        )
    )


def speech(folder, src, line):
    slot = line["end"] - line["start"]
    speed = line.get("speed", 1)
    if length(src) / speed > slot + 0.0001:
        if line.get("fit") != "stretch":
            raise ValueError(f"Speech exceeds {slot}s slot")
        speed = length(src) / slot
    wav = ff(
        folder / "line.wav",
        "-i",
        src,
        "-vn",
        "-af",
        f"atempo={speed},aresample=48000",
        "-ac",
        1,
    )
    if length(wav) > slot + 0.001:
        if line.get("fit") != "stretch":
            raise ValueError("Speech exceeds slot after tempo adjustment")
        wav = ff(
            folder / "fit.wav", "-i", wav, "-af", f"atempo={length(wav) / slot * 1.04}"
        )
        if length(wav) > slot + 0.001:
            raise ValueError("Cannot fit speech without cutting words")
    return wav


def levels(args, graph):
    """Measure the complete mix, including effects after a long silent opening."""
    result = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-hide_banner",
            "-nostats",
            "-xerror",
            *args,
            "-filter_complex",
            graph + ",loudnorm=print_format=json[out]",
            "-map",
            "[out]",
            "-f",
            "null",
            "-",
        ],
        stderr=subprocess.PIPE,
        check=True,
    )
    log = result.stderr
    stats = json.loads(log[log.rindex(b"{") : log.rindex(b"}") + 1])
    return float(stats["input_i"]), float(stats["input_tp"])


def peaked(folder, sound, level):
    """Generated sounds come at any level. Bring the loudest moment to the given one."""
    log = subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-i", str(sound)]
        + ["-af", "volumedetect", "-f", "null", "-"],
        capture_output=True,
        text=True,
        encoding="utf8",
        check=True,
    ).stderr
    found = re.search(r"max_volume: (-?[\d.]+) dB", log)
    if not found or float(found[1]) < -60:
        raise ValueError("The generated sound is silent")
    return ff(
        folder / "peaked.wav",
        *("-i", sound, "-af", f"volume={level - float(found[1]):.2f}dB"),
        *("-c:a", "pcm_f32le"),
    )


def mix(folder, tracks, d, m):
    args = []
    graph = []
    groups = {}
    for i, (kind, p, t) in enumerate(tracks):
        start = t.get("start", t.get("start_time", 0))
        duration = min(d - start, t.get("end", d) - start, t.get("duration", d))
        if duration <= 0:
            raise ValueError("Track outside video")
        if t.get("loop"):
            args += ["-stream_loop", "-1"]
        elif kind != "native":
            duration = min(duration, length(p))
        args += ["-i", p]
        chain = [
            "aresample=48000",
            "aformat=sample_fmts=fltp:channel_layouts=stereo",
            f"atrim=end_sample={round(duration * 48000)}",
            "asetpts=PTS-STARTPTS",
            f"volume={t.get('volume', 1) * m.get(kind, 1)}",
        ]
        if t.get("muffled"):
            chain.extend(["lowpass=f=900", "volume=-4dB"])
        if pan := t.get("pan"):
            left, right = 1 - max(0, pan), 1 + min(0, pan)
            chain.append(f"pan=stereo|c0={left}*c0|c1={right}*c1")
        for key, mode in [("fade_in", "in"), ("fade_out", "out")]:
            samples = round(t.get(key, 0) * 48000)
            if samples:
                first = (
                    max(0, round(duration * 48000) - samples) if mode == "out" else 0
                )
                chain.append(f"afade=t={mode}:ss={first}:ns={samples}")
        if kind == "native":
            for k, _, line in tracks:
                if k == "dialogue":
                    chain.append(
                        f"volume=0:enable='between(t,{max(0, line['start'] - 0.03)},{line['end'] + 0.03})'"
                    )
        chain.extend(
            [
                f"adelay={round(start * 48000)}S:all=1",
                "apad",
                f"atrim=end_sample={round(d * 48000)}",
            ]
        )
        graph.append(f"[{i}:a]" + ",".join(chain) + f"[x{i}]")
        groups.setdefault(kind, []).append(f"[x{i}]")
    for k, refs in groups.items():
        graph.append("".join(refs) + f"amix=inputs={len(refs)}:normalize=0[{k}]")
    inputs = {k: f"[{k}]" for k in groups}
    if m.get("ducking", True) and "music" in groups and "dialogue" in groups:
        graph.extend(
            [
                "[dialogue]asplit[voice][key]",
                "[music][key]sidechaincompress=threshold=0.02:ratio=8:attack=12:release=250[bg]",
            ]
        )
        inputs.update(music="[bg]", dialogue="[voice]")
    tail = "".join(inputs.values()) + f"amix=inputs={len(inputs)}:normalize=0"
    if "lufs" in m and "effects" in groups:
        loudness, peak = levels(args, ";".join([*graph, tail]))
        # A single gain keeps the balance with speech. True peak takes priority.
        gain = m["lufs"] - loudness if isfinite(loudness) else 0
        tail += f",volume={min(gain, -2 - peak):.6f}dB"
    elif "lufs" in m:
        tail += f",loudnorm=I={m['lufs']}:TP=-2:LRA=11,aresample=48000"
    graph.append(
        tail
        + f",alimiter=limit=0.85:level=0:latency=1,apad,atrim=end_sample={round(d * 48000)}[out]"
    )
    return ff(
        folder / "mix.wav",
        *args,
        "-filter_complex",
        ";".join(graph),
        "-map",
        "[out]",
        "-c:a",
        "pcm_s24le",
    )


def visual(folder, p, o, events):
    d, f, w, h, _ = info(p)
    filters = []
    if "width" in o:
        size = f"{o['width']}:{o['height']}"
        filters.extend(
            [
                f"scale={size}:force_original_aspect_ratio=decrease",
                f"pad={size}:(ow-iw)/2:(oh-ih)/2",
                "setsar=1",
            ]
        )
    if "fps" in o:
        rate = o["fps"]
        filters.append(
            f"tpad=stop_mode=clone:stop_duration=1,minterpolate=fps={rate},trim=duration={d}"
            if o.get("interpolate")
            else f"fps={rate}"
        )
    if events:
        filters += subtitles.filters(
            dict(
                font=o["font"], events=events, language="und", style=o.get("style", {})
            ),
            d,
            folder,
        )
    return ff(
        folder / "picture.mp4",
        "-i",
        p,
        "-an",
        "-vf",
        ",".join(filters + ["format=yuv420p"]),
        "-c:v",
        o.get("codec", "libx264"),
        "-crf",
        o.get("crf", 18),
        "-preset",
        o.get("preset", "medium"),
    )


def stamp(s):
    ms = round(s * 1000)
    return (
        f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"
    )


def srt(folder, events):
    out = folder / "captions.srt"
    out.write_text(
        "".join(
            f"{i}\n{stamp(e['start'])} --> {stamp(e['end'])}\n{e['text']}\n\n"
            for i, e in enumerate(sorted(events, key=lambda x: x["start"]), 1)
        ),
        encoding="utf8",
    )
    return out


def probe(p):
    data = json.loads(
        subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_streams",
                "-show_format",
                "-of",
                "json",
                str(p),
            ]
        )
    )
    v = next((s for s in data["streams"] if s["codec_type"] == "video"), None)
    if not v:
        raise ValueError(f"No video stream in {p}")
    return float(data["format"]["duration"]), v, data
