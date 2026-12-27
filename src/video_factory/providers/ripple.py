"""Opt-in single-shot edit. Calibration belongs to trusted local configuration."""

from math import ceil
from pathlib import Path

from video_factory.images import read_image
from video_factory.postprocessing import media
from video_factory.postprocessing.regions import encode
from video_factory.providers.vision import frames
from video_factory.providers.wangp import WanGP
from video_factory.storage import digest, environment, read

MODEL = "ltx2_25_22B_distilled"
LORA = "LTX25_Ripple_v11.safetensors"


def length(n, offset):
    if type(offset) is not int or offset not in (0, 1) or not 1 <= n <= 480:
        raise ValueError("Unverified offset or unsupported Ripple interval")
    # Reserve one slot for the edited still, including zero-delay models.
    return max(9, 8 * ceil(n / 8) + 1)


def profile():
    env = environment()
    if not {MODEL, "ripple"} <= set(env.get("installed", [])):
        raise ValueError("Ripple disabled or weights undeclared")
    wan = env["wan"]
    definition = read(wan / "defaults" / (MODEL + ".json"))
    if (
        definition["model"]["architecture"] != "ltx2_25_22B"
        or definition["num_inference_steps"] != 8
    ):
        raise ValueError("Incompatible LTX profile")
    local = [wan / "ckpts" / Path(url).name for url in definition["model"]["URLs"]]
    bases = [p for p in local if p.is_file()]
    loras = list(wan.rglob(LORA))
    if len(bases) != 1 or len(loras) != 1:
        raise ValueError("Missing or ambiguous Ripple weights")
    calibration = read(env["ripple_calibration"])
    if (
        calibration.get("revision") != env["revision"]
        or calibration.get("digests") != [digest(p) for p in bases + loras]
        or not calibration.get("evidence")
    ):
        raise ValueError("Unverified Ripple calibration")
    length(1, calibration["offset"])
    return calibration


def restore(src, count, start, end, rendered, offset):
    _, v, _ = media.probe(rendered)
    if (
        int(v["nb_frames"]) != length(end - start, offset)
        or media.info(rendered)[1:4] != media.info(src)[1:4]
    ):
        raise ValueError("Unexpected Ripple output")
    edits = frames(rendered, offset, offset + end - start, 1)
    for i, image in frames(src, 0, count, 1):
        if start <= i < end:
            image = next(edits)[1]
        yield image


def repair(folder, src, count, rule, calibration, provider=None):
    start, end = rule["start"], rule["end"]
    offset = calibration["offset"]
    padded = length(end - start, offset)
    _, fps, w, h, _ = media.info(src)
    if w % 32 or h % 32 or w * h > 2088960 or not fps.is_integer():
        raise ValueError("Unsupported Ripple geometry or fps")
    still = read_image(rule["reference"])
    if still is None or still.shape[:2] != (h, w):
        raise ValueError("Edited frame must match source")

    def guide():
        yield still
        for _, image in frames(src, start, end, 1):
            yield image
        for _ in range(padded - 1 - (end - start)):
            yield image

    path = encode(folder / "guide.mp4", src, guide(), padded, audio=False)
    settings = dict(
        model_type=MODEL,
        seed=rule["seed"],
        resolution=f"{w}x{h}",
        video_length=padded,
        force_fps=str(int(fps)),
        num_inference_steps=8,
        video_prompt_type="VG|",
        video_guide=str(path),
        image_refs=[],
        image_prompt_type="",
        activated_loras=[LORA],
        loras_multipliers=str(rule.get("multiplier", 1.2)),
        input_video_strength=1.0,
        denoising_strength=1.0,
        prompt="Follow source motion, timing and composition. Propagate the first frame edit. "
        + rule.get("description", ""),
    )
    provider = provider or WanGP(environment())
    work = folder.parent / "submission"
    work.mkdir(exist_ok=True)
    rendered = provider.submit("video", settings, work, "ripple")
    return encode(
        folder / "restored.mp4",
        src,
        restore(src, count, start, end, rendered, offset),
        count,
    )
