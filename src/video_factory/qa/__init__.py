import json
import subprocess

import numpy as np


def qa(folder, p, expected, q):
    from video_factory.postprocessing.media import info, probe

    d, f, w, h, a = info(p)
    flags = []
    ed, ef, ew, eh, ea = expected
    if (
        (w, h) != (ew, eh)
        or abs(f - ef) > 0.01
        or abs(d - ed) > 1 / ef + 0.002
        or bool(a) != ea
    ):
        raise ValueError("Unexpected export properties")
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-xerror",
        "-i",
        str(p),
        "-vf",
        "scale=64:36,format=gray",
        "-fps_mode",
        "passthrough",
        "-f",
        "rawvideo",
        "-",
    ]
    frames = (
        np.frombuffer(subprocess.check_output(cmd), np.uint8)
        .reshape(-1, 2304)
        .astype("f")
    )
    if abs(len(frames) / f - d) > 1 / f + 0.002:
        raise ValueError("Decoded frame count mismatch")
    delta = np.abs(np.diff(frames, axis=0)).mean(1)
    for name, mask in [
        ("black", frames.mean(1) < 6),
        ("white", frames.mean(1) > 249),
        ("cut", np.r_[False, delta > q.get("cut", 45)]),
        (
            "flash",
            np.r_[False, (delta[1:] > 35) & (delta[:-1] > 35), False][: len(frames)],
        ),
        ("freeze", np.r_[False, delta < 0.15]),
    ]:
        for i, j in np.flatnonzero(np.diff(np.r_[False, mask, False])).reshape(-1, 2):
            if name != "freeze" or (j - i) / f >= q.get("freeze", 0.5):
                flags.append([name, i / f, j / f])
    report = dict(
        seconds=d,
        fps=f,
        size=[w, h],
        frames=len(frames),
        flags=flags,
        review="NEEDS_REVIEW",
        semantic={
            k: "unverified" for k in ("characters", "identity", "objects", "camera")
        },
    )
    if a:
        v = probe(p)[1]
        offset = float(a.get("start_time", 0)) - float(v.get("start_time", 0))
        report.update(offset=offset, drift=float(a["duration"]) - d + offset)
        if max(abs(offset), abs(report["drift"])) > 0.05:
            flags.append(["av_sync"])
        audio = np.frombuffer(
            subprocess.check_output(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-xerror",
                    "-i",
                    str(p),
                    "-vn",
                    "-ar",
                    "48000",
                    "-ac",
                    "2",
                    "-f",
                    "f32le",
                    "-",
                ]
            ),
            "<f4",
        )
        report["peak"] = float(np.abs(audio).max())
        if report["peak"] >= 1:
            flags.append(["clipping"])
        quiet = (
            np.max(np.abs(audio[: audio.size // 960 * 960].reshape(-1, 960)), 1) < 0.001
        )
        for i, j in np.flatnonzero(np.diff(np.r_[False, quiet, False])).reshape(-1, 2):
            if (j - i) / 100 >= q.get("silence", 1) and not any(
                x <= i / 100 and y >= j / 100 for x, y in q.get("allowed_silence", [])
            ):
                flags.append(["silence", i / 100, j / 100])
    out = folder / "qa.json"
    out.write_text(json.dumps(report, indent=2), encoding="utf8")
    return out
