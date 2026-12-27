"""Immutable frame-indexed observations. Never extrapolate missing masks."""

import os
import subprocess
from pathlib import Path

import cv2
import numpy as np

from video_factory.images import write_image
from video_factory.storage import digest, environment, read, write

from .vision_worker import frames

SAM = ["sam3/sam3.1_multiplex_bf16.safetensors", "sam3/bpe_simple_vocab_16e6.txt.gz"]
MAT = ["mask/config.json", "mask/matanyone.safetensors"]
DEPTH = ["depth/depth_anything_v2_vitl.pth"]


def crop(image, box):
    x, y, w, h = box
    if (
        min(x, y) < 0
        or min(w, h) < 2
        or y + h > image.shape[0]
        or x + w > image.shape[1]
    ):
        raise ValueError("Region outside frame")
    return image[y : y + h, x : x + w]


def match(image, template, threshold):
    h, w = template.shape[:2]
    # Absolute RMS also works for solid-colour props.
    costs = cv2.matchTemplate(image, template, cv2.TM_SQDIFF)
    scores = 1 - np.sqrt(np.maximum(costs, 0) / (3.0 * w * h)) / 255
    _, peak, _, (x, y) = cv2.minMaxLoc(scores)
    # Count spatially independent peaks, suppress the whole neighbourhood.
    boxes = []
    while peak >= threshold and len(boxes) < 16:
        boxes.append([x, y, w, h])
        scores[max(0, y - h + 1) : y + h, max(0, x - w + 1) : x + w] = -1
        _, peak, _, (x, y) = cv2.minMaxLoc(scores)
    return boxes


def infer(folder, src, count, track, files):
    config = environment()
    spec = dict(
        src=str(src), count=count, wan=str(config["wan"]), files=list(map(str, files))
    )
    if track:
        spec.update(
            label=track["label"],
            frame=track.get("frame", 0),
            follow=track.get("matanyone", False),
            min_score=track.get("min_score", 0.7),
        )
    else:
        spec["depth"] = True
    path = folder / "job.json"
    write(path, spec)
    with (folder / "worker.log").open("wb") as log:
        subprocess.run(
            [
                config["python"],
                "-B",
                Path(__file__).with_name("vision_worker.py"),
                path,
            ],
            cwd=folder,
            stdout=log,
            stderr=subprocess.STDOUT,
            check=True,
            env=dict(os.environ, HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1"),
            timeout=7200,
        )


def normalize(folder, count, cuts):
    records = []
    for a, b in zip([0, *sorted(cuts)], [*sorted(cuts), count]):
        lo, hi = np.inf, -np.inf
        for i in range(a, b):
            m = np.load(folder / f"{i}.npy")
            if not np.isfinite(m).all():
                raise ValueError("Invalid depth")
            lo = min(lo, float(m.min()))
            hi = max(hi, float(m.max()))
        if hi <= lo:
            raise ValueError("No depth variation")
        for i in range(a, b):
            m = np.load(folder / f"{i}.npy")
            p = folder / f"{i}.png"
            if not write_image(
                str(p), np.rint((m - lo) * 65535.0 / (hi - lo)).astype(np.uint16)
            ):
                raise IOError("Depth write")
            records.append(dict(frame=i, path=p.name, sha256=digest(p), range=[lo, hi]))
    return records


def analyze(folder, src, count, track, files, cuts):
    if not track or "label" in track:
        infer(folder, src, count, track, files)
    out = folder / "index.json"
    if not track:
        write(out, normalize(folder, count, cuts))
        return out
    index = track.get("frame", 0)
    threshold = track.get("min_score", 0.7 if "label" in track else 0.96)
    template = None
    if "box" in track:
        template = crop(next(frames(src, index, index + 1, 1))[1], track["box"]).copy()
    else:
        seed = read(folder / "score.json")
    results = []
    for i, image in frames(src, 0, count, 1):
        boxes = []
        score = 0.0
        raw = folder / f"{i}.npy"
        if template is not None:
            boxes = match(image, template, threshold)
            mask = np.zeros(image.shape[:2], np.uint8)
            for box in boxes:
                crop(mask, box)[:] = 255
            if boxes:
                score = (
                    1
                    - float(
                        np.mean((crop(image, boxes[0]).astype(float) - template) ** 2)
                        ** 0.5
                    )
                    / 255
                )
        elif raw.exists():
            mask = np.load(raw)
            if mask.shape != image.shape[:2]:
                raise ValueError("Wrong mask dimensions")
            fg = mask >= 128
            if fg.any():
                score = seed if i == index else min(seed, float(mask[fg].mean()) / 255)
                if score >= threshold:
                    boxes = [list(cv2.boundingRect(fg.astype(np.uint8)))]
        sampled = template is not None or i == index or track.get("matanyone", False)
        if boxes and min(boxes[0][2:]) < 2:
            boxes = []
        row = dict(
            frame=i,
            boxes=boxes,
            confidence=score,
            status="lost" if sampled else "unobserved",
            method="template"
            if template is not None
            else "sam"
            if i == index
            else "matanyone",
        )
        if boxes and score >= threshold:
            p = folder / f"{i}.png"
            if not write_image(str(p), mask):
                raise IOError("Mask write")
            row.update(status="detected", path=p.name, sha256=digest(p))
        else:
            row["boxes"] = []
        results.append(row)
    write(out, results)
    return out


def observe(cache, src, count, cfg):
    out = {}
    errors = {}
    tasks = [(t["id"], t) for t in cfg.get("tracks", [])]
    if cfg.get("depth"):
        tasks.append(("$depth", None))
    for name, t in tasks:
        try:
            names = (
                DEPTH
                if not t
                else []
                if "box" in t
                else SAM + (MAT if t.get("matanyone") else [])
            )
            files = [environment()["wan"] / "ckpts" / p for p in names]
            cuts = cfg.get("cuts", [])
            if t and t.get("matanyone") and cuts:
                raise ValueError("Split tracked shots at cuts")
            key = [src, count, t, files, cuts, "analysis-2"]

            def make(folder):
                return analyze(folder, src, count, t, files, cuts)

            index = cache.stage("observations", key, make)

            def valid(row):
                if "path" not in row:
                    return True
                path = index.parent / row["path"]
                return path.is_file() and digest(path) == row["sha256"]

            if not all(map(valid, read(index))):
                from video_factory.postprocessing import Cache

                index = Cache(cache.root, redo="observations").stage(
                    "observations", key, make
                )
            out[name] = str(index)
        except Exception as exc:
            errors[name] = str(exc)
    return out, errors
