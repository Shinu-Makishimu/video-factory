"""Executed from the installed WanGP root in a disposable Python process."""

import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, os.getcwd())
from shared.utils import files_locator  # noqa: E402

files_locator.set_checkpoints_paths([os.environ["FACTORY_WEIGHTS"], "ckpts", "."])
path = Path(sys.argv[1])
s = json.loads(path.read_text(encoding="utf8"))
src = s["video"]
if s["provider"] == "mmaudio":
    from postprocessing.mmaudio.mmaudio import video_to_audio

    video_to_audio(
        src,
        s["prompt"],
        s.get("negative_prompt", ""),
        s["seed"],
        25,
        4.5,
        s["duration"],
        str(path.parent / "effect.wav"),
        audio_file_only=True,
    )
else:
    import numpy as np
    import torch
    from postprocessing.seedvr2 import runtime
    from postprocessing.seedvr2.wgp_bridge import SeedVR2Bridge

    root = Path(os.environ["FACTORY_WEIGHTS"]) / "SeedVR2"
    paths = runtime.SeedVR2Paths(
        *[
            str(root / name)
            for name in (
                SeedVR2Bridge.TRANSFORMER_FILENAME,
                SeedVR2Bridge.VAE_FILENAME,
                SeedVR2Bridge.POSITIVE_EMBEDDING_FILENAME,
            )
        ]
    )
    runtime.load_models(paths, init_pipe=lambda pipe, kw, profile: profile, profile=1)
    w, h = s["size"]
    raw = subprocess.check_output(
        [
            "ffmpeg",
            "-v",
            "error",
            "-xerror",
            "-i",
            src,
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "-",
        ]
    )
    sample = torch.from_numpy(
        np.frombuffer(raw, np.uint8).reshape(-1, h, w, 3).copy()
    ).permute(3, 0, 1, 2)
    from mmgp import offload

    offload.shared_state["_attention"] = "sdpa"
    result, _ = runtime.upscale_video(
        sample, 2.0, seed=s["seed"], vae_tile_size=512, window_size=33, window_overlap=5
    )
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-s",
            f"{2 * w}x{2 * h}",
            "-r",
            str(s["fps"]),
            "-i",
            "-",
            "-pix_fmt",
            "yuv420p",
            "-crf",
            "15",
            str(path.parent / "up.mp4"),
        ],
        input=result.permute(1, 2, 3, 0).numpy().tobytes(),
        check=True,
    )
