"""Local WanGP SAM 3.1 image worker. No tracker or remote weights."""

import json
import sys
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image


def processor(weights, device):
    sys.path.insert(0, str(weights.parents[2]))
    from preprocessing.sam3 import build_sam3_image_model
    from preprocessing.sam3.model.decoder import TransformerDecoder
    from preprocessing.sam3.model.sam3_image_processor import Sam3Processor
    from safetensors import safe_open

    # WanGP's image builder reads torch checkpoints. The multiplex safetensors
    # file shares the three image scales, omitting the discarded fourth scale.
    # WanGP hard-codes CUDA when precomputing decoder coordinates, even on CPU.
    coords = TransformerDecoder._get_coords

    def selected(h, w, **kwargs):
        return coords(h, w, device)

    with patch.object(TransformerDecoder, "_get_coords", staticmethod(selected)):
        model = build_sam3_image_model(
            bpe_path=str(weights.with_name("bpe_simple_vocab_16e6.txt.gz")),
            load_from_HF=False,
            device="cpu",
        )
    model.backbone.vision_backbone.convs = model.backbone.vision_backbone.convs[:3]
    model.backbone.scalp = 0
    with safe_open(str(weights), framework="pt", device="cpu") as data:
        # Leave generated buffers (including rotary frequencies) in place.
        for name, parameter in model.named_parameters():
            parameter.copy_(data.get_tensor("detector." + name))
    return Sam3Processor(model.to(device), device=device)


def segment(sam, picture, phrases, mask):
    with Image.open(picture) as image:
        state = sam.set_image(image.convert("RGB"))
        union = np.zeros((image.height, image.width), np.float32)
    rows = []
    for phrase in phrases:
        result = sam.set_text_prompt(phrase, state)
        scores = result["scores"]
        score, area = 0.0, 0.0
        if len(scores):
            # Despite the name, Sam3Processor already applied sigmoid.
            alpha = result["masks_logits"].amax(0)[0].float().cpu().numpy()
            np.maximum(union, alpha, out=union)
            score = float(scores.max())
            area = float((alpha > 0.5).mean())
        rows.append(dict(phrase=phrase, score=score, area=area))
    Image.fromarray((union * 255).round().astype(np.uint8)).save(mask)
    return dict(input=picture, mask=str(mask), phrases=rows)


def run(job):
    import torch

    torch.set_num_threads(4)
    device = job.get("device") or ("cuda" if torch.cuda.is_available() else "cpu")
    output = Path(job["output"])
    pictures = job["input"]
    if isinstance(pictures, str):
        pictures = [pictures]
    # Parts of the model cast to bfloat16 on their own and expect autocast.
    with torch.inference_mode(), torch.autocast(device, torch.bfloat16):
        sam = processor(Path(job["model"]).resolve(), device)
        rows = [
            segment(sam, picture, job["phrases"], output.with_suffix(f".{i}.png"))
            for i, picture in enumerate(pictures)
        ]
    output.write_text(json.dumps(rows, indent=2), encoding="utf8")


if __name__ == "__main__":
    run(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8-sig")))
