"""Offline WanGP preprocessing bridge. All coordinates are decoded pixels."""

import json
import sys
from pathlib import Path

import cv2
import numpy as np


def segment(image, label, weights, vocabulary):
    from PIL import Image
    from preprocessing.sam3 import preprocessor as sam

    predictor = sam._load_predictor(
        checkpoint_path=str(weights), version="sam3.1", bpe_path=str(vocabulary)
    )
    try:
        session = predictor.handle_request(
            dict(
                type="start_session",
                resource_path=[Image.fromarray(image[:, :, ::-1])],
                offload_video_to_cpu=True,
            )
        )["session_id"]
        with sam._autocast_context():
            out = predictor.handle_request(
                dict(type="add_prompt", session_id=session, frame_index=0, text=label)
            )["outputs"]
            print("SAM outputs", out.keys(), flush=True)
            scores = np.asarray(sam._to_numpy(out["out_probs"]))
            if not scores.size:
                return np.zeros(image.shape[:2], np.uint8), 0.0
            return np.asarray(sam._to_numpy(out["out_binary_masks"]))[
                scores.argmax()
            ].squeeze().astype(np.uint8) * 255, float(scores.max())
    finally:
        predictor.shutdown()


def frames(src, start, stop, step):
    cap = cv2.VideoCapture(str(src))
    try:
        for i in range(start, stop, step):
            if i == start or step < 0:
                if not cap.set(cv2.CAP_PROP_POS_FRAMES, i):
                    raise ValueError("Frame seek failed")
            ok, image = cap.read()
            if not ok:
                raise ValueError(f"Missing frame {i}")
            yield i, image
    finally:
        cap.release()


def depth(src, count, weights, root):
    from preprocessing.depth_anything_v2.depth import DepthV2Annotator

    model = DepthV2Annotator(dict(PRETRAINED_MODEL=str(weights))).model
    for i, image in frames(src, 0, count, 1):
        np.save(root / f"{i}.npy", model.infer_image(image, 518))


def follow(src, count, index, mask, config, weights, root):
    import torch
    from mmgp import offload
    from omegaconf import OmegaConf
    from preprocessing.matanyone.matanyone.inference.inference_core import InferenceCore
    from preprocessing.matanyone.matanyone.model.matanyone import MatAnyone
    from torchvision.transforms.functional import to_tensor

    spec = json.loads(config.read_text(encoding="utf-8-sig"))
    model = MatAnyone(
        OmegaConf.create(spec["cfg"]), single_object=spec.get("single_object", True)
    ).eval()
    offload.load_model_data(
        model, str(weights), writable_tensors=False, default_dtype=None
    )
    model.cuda()
    with torch.inference_mode(), torch.autocast("cuda"):
        for direction, end in [(1, count), (-1, -1)]:
            last = None
            current = mask
            for j, (i, image) in enumerate(frames(src, index, end, direction)):
                frame = to_tensor(cv2.cvtColor(image, cv2.COLOR_BGR2RGB)).cuda()
                if j % 96 == 0:
                    engine = InferenceCore(model, cfg=model.cfg)
                    prev = last if j else frame
                    engine.step(prev, torch.from_numpy(current).cuda(), objects=[1])
                    for _ in range(5):
                        engine.step(prev, first_frame_pred=True)
                last = frame
                if j:
                    alpha = (
                        engine.output_prob_to_mask(engine.step(frame))
                        .float()
                        .cpu()
                        .numpy()
                        .squeeze()
                    )
                    current = np.clip(alpha * 255, 0, 255).astype(np.uint8)
                    np.save(root / f"{i}.npy", current)
                    if current.max() < 128:
                        break


def main(path):
    spec = json.loads(path.read_text(encoding="utf-8-sig"))
    sys.path.insert(0, spec["wan"])
    root = path.parent
    files = list(map(Path, spec["files"]))
    src, count = spec["src"], spec["count"]
    if spec.get("depth"):
        depth(src, count, files[0], root)
        return
    index = spec["frame"]
    image = next(frames(src, index, index + 1, 1))[1]
    mask, score = segment(image, spec["label"], *files[:2])
    np.save(root / f"{index}.npy", mask)
    (root / "score.json").write_text(json.dumps(score, allow_nan=False))
    if spec.get("follow") and score >= spec["min_score"] and mask.any():
        follow(src, count, index, mask, *files[2:], root)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
