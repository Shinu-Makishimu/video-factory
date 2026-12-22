"""Isolate WanGP jobs in short-lived processes under the factory lock."""

import os
import subprocess
import threading
import time
from pathlib import Path

from video_factory.storage import environment, write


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
    if len(outputs) != 1:
        raise RuntimeError(f"Expected one output in {folder}, got {outputs}")
    return outputs[0]
