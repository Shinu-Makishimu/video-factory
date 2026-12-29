import json
import subprocess

import numpy as np


def edited(entry):
    """Return the clip used in the edit, after lip sync and accepted repairs."""
    for key in ("selected", "performance", "final", "review_export"):
        if entry.get(key):
            return entry[key]
    raise ValueError("Missing edited clip")


def blocks(cmd, size):
    with subprocess.Popen(cmd, stdout=subprocess.PIPE) as proc:
        while chunk := proc.stdout.read(size):
            yield chunk
        if proc.wait():
            raise ValueError("QA decode failed")


def qa(folder, p, expected, q):
    from video_factory.postprocessing.media import info, probe

    probed = probe(p)
    d, f, w, h, a = info(p, probed)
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
    means = []
    changes = []
    last = None
    for raw in blocks(cmd, 2304 * 128):
        batch = np.frombuffer(raw, np.uint8).reshape(-1, 2304).astype("f")
        means.extend(batch.mean(1))
        if last is not None:
            batch = np.vstack((last, batch))
        changes.extend(np.abs(np.diff(batch, axis=0)).mean(1))
        last = batch[-1].copy()
    if not means or abs(len(means) / f - d) > 1 / f + 0.002:
        raise ValueError("Decoded frame count mismatch")
    mean = np.asarray(means)
    delta = np.asarray(changes)
    for name, mask in [
        ("black", mean < 6),
        ("white", mean > 249),
        ("cut", np.r_[False, delta > q.get("cut", 45)]),
        (
            "flash",
            np.r_[False, (delta[1:] > 35) & (delta[:-1] > 35), False][: len(mean)],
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
        frames=len(mean),
        flags=flags,
        review="NEEDS_REVIEW",
        semantic={
            k: "unverified" for k in ("characters", "identity", "objects", "camera")
        },
    )
    if a:
        v = probed[1]
        offset = float(a.get("start_time", 0)) - float(v.get("start_time", 0))
        report.update(offset=offset, drift=float(a["duration"]) - d + offset)
        if max(abs(offset), abs(report["drift"])) > 0.05:
            flags.append(["av_sync"])
        cmd = [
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
        peak = 0.0
        peaks = []
        for raw in blocks(cmd, 960 * 4 * 100):
            samples = np.abs(np.frombuffer(raw, "<f4"))
            peak = max(peak, float(samples.max()))
            peaks.extend(samples[: samples.size // 960 * 960].reshape(-1, 960).max(1))
        report["peak"] = peak
        if peak >= 1:
            flags.append(["clipping"])
        quiet = np.asarray(peaks) < 0.001
        for i, j in np.flatnonzero(np.diff(np.r_[False, quiet, False])).reshape(-1, 2):
            if (j - i) / 100 >= q.get("silence", 1) and not any(
                x <= i / 100 and y >= j / 100 for x, y in q.get("allowed_silence", [])
            ):
                flags.append(["silence", i / 100, j / 100])
    out = folder / "qa.json"
    out.write_text(json.dumps(report, indent=2), encoding="utf8")
    return out
