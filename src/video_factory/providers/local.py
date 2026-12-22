"""Isolate WanGP jobs in short-lived processes under the factory lock."""

import os
import subprocess
import threading
import time
from pathlib import Path

from video_factory.storage import environment, write


def verify_workers(config, models):
    if not models:
        return
    missing = set(models) - set(config.get("installed", []))
    if missing:
        raise ValueError(f"Verify weights and add to installed: {sorted(missing)}")
    required = ["wan"]
    if set(models) - {"vieneu"}:
        required.append("python")
    if "vieneu" in models:
        required.extend(["voice_home", "voice_python"])
    if set(models) & {"seedvr2", "mmaudio"}:
        required.append("weights")
    for name in required:
        if name not in config or not config[name].exists():
            raise ValueError(f"Configure existing {name} path")
    for model in models:
        if model in ("seedvr2", "mmaudio"):
            directory = config["weights"] / (
                "SeedVR2" if model == "seedvr2" else "mmaudio"
            )
            if not directory.is_dir() or not any(directory.iterdir()):
                raise ValueError(f"Missing weights in {directory}")


def job(folder, settings, video=False):
    config = environment()
    model = settings.get("provider") or settings["model_type"]
    if model not in config.get("installed", []):
        raise ValueError(f"Verify local weights and add {model} to installed")
    WAN = config["wan"]
    folder = folder.resolve()
    folder.mkdir(parents=True, exist_ok=False)
    spec = folder / "request.json"
    write(spec, settings)
    env = dict(os.environ, PYTHONUTF8="1", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    if settings.get("provider") == "vieneu":
        env["HF_HOME"] = str(config["voice_home"])
        cmd = [
            config["voice_python"],
            "-c",
            """import json,sys,soundfile
from vieneu import Vieneu
s=json.load(open(sys.argv[1],encoding='utf-8'))
m=Vieneu(mode='v3nano')
a=m.infer(s['text'],voice=s.get('voice'),ref_audio=s.get('reference_audio'),seed=s['seed'])
soundfile.write(sys.argv[2],a,m.sample_rate)""",
            spec,
            folder / "speech.wav",
        ]
    elif settings.get("provider") in ("mmaudio", "seedvr2"):
        env["FACTORY_WEIGHTS"] = str(config["weights"])
        cmd = [config["python"], Path(__file__).with_name("worker.py"), spec]
    else:
        cmd = [
            config["python"],
            "-u",
            "wgp.py",
            "--process",
            spec,
            "--output-dir",
            folder,
        ]
    samples = []
    stop = threading.Event()

    def monitor():
        while not stop.is_set():
            try:
                samples.append(
                    int(
                        subprocess.check_output(
                            [
                                "nvidia-smi",
                                "--query-gpu=memory.used",
                                "--format=csv,noheader,nounits",
                            ],
                            timeout=4,
                        )
                    )
                )
            except Exception:
                break
            stop.wait(1)

    with (folder / "backend.log").open("wb") as log:
        start = time.monotonic()
        t = threading.Thread(target=monitor, daemon=True)
        t.start()
        try:
            subprocess.run(
                cmd,
                cwd=WAN,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                check=True,
                timeout=3600,
            )
        finally:
            stop.set()
            t.join()
            write(
                folder / "metrics.json",
                dict(
                    seconds=time.monotonic() - start,
                    device_peak_MiB=max(samples, default=None),
                    samples=samples,
                ),
            )
    outputs = [
        p
        for p in folder.rglob("*")
        if p.suffix.lower()
        in ((".mp4", ".mkv") if video else (".wav", ".flac", ".mp3", ".m4a", ".ogg"))
    ]
    if video and model == "infinitetalk" and len(outputs) > 1:
        # Sliding windows save cumulative previews. Accept only a unique full timeline.
        from video_factory.postprocessing.media import probe

        outputs = [
            p
            for p in outputs
            if int(probe(p)[1].get("nb_frames", 0)) == settings["video_length"]
        ]
    if len(outputs) != 1:
        raise RuntimeError(f"Expected one output in {folder}, got {outputs}")
    return outputs[0]
