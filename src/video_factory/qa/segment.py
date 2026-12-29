"""Cache SAM masks separately from the edit and its restored background."""

import subprocess
from pathlib import Path

from video_factory.postprocessing import fingerprint
from video_factory.qa import hybrid, speech
from video_factory.storage import digest, read

SEGMENT_VERSION = 1


def mask(folder, edited, phrases, config):
    model = Path(config["segment_model"])
    key = fingerprint(
        [SEGMENT_VERSION, digest(edited), phrases, str(model), model.stat().st_mtime_ns]
    )
    work = folder / ("segment-" + key[:16])
    output = work / "masks.json"
    path = Path(read(output)[0]["mask"]) if output.exists() else None
    if not path or not path.is_file():
        device, _ = speech.choose_device(model, config)
        cfg = dict(model=str(model), python=str(config["python"]))

        def run(target):
            hybrid.worker(
                work,
                target,
                dict(cfg, device=target),
                edited,
                output,
                executable="segment_worker.py",
                phrases=phrases,
            )

        try:
            run(device)
        except (RuntimeError, subprocess.TimeoutExpired):
            if device == "cpu":
                raise
            run("cpu")
        path = Path(read(output)[0]["mask"])
    return path, fingerprint([key, digest(path)])[:16]
