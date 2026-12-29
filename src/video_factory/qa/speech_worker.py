"""Offline worker executed by the configured ML interpreter."""

import json
import subprocess
import sys
from pathlib import Path

import numpy as np

if __package__:
    from .speech_chain import align, once, ranked, removals, said, words
else:
    from speech_chain import align, once, ranked, removals, said, words


SPARSE_SECONDS = 2.5
MIN_LETTERS_PER_SECOND = 6
MAX_PARTS = 3


def refine(spans, read, detect):
    """Retry sparse readings once, grouping regions across the smaller gaps."""
    refined, alone = [], []
    for span, text in zip(spans, read(spans), strict=True):
        start, end = span
        original = "".join(once(words(text)))
        seconds = end - start
        if (
            seconds > SPARSE_SECONDS
            and len(original) < seconds * MIN_LETTERS_PER_SECOND
        ):
            base = round(start * 16000)
            regions = detect(base, round(end * 16000))
            gaps = sorted(
                (
                    (left["end"], right["start"])
                    for left, right in zip(regions, regions[1:])
                    if left["end"] < right["start"]
                ),
                key=lambda gap: gap[1] - gap[0],
                reverse=True,
            )[: MAX_PARTS - 1]
            if gaps:
                parts = []
                a = start
                for left, right in sorted(gaps):
                    parts.append([a, (base + left) / 16000])
                    a = (base + right) / 16000
                parts.append([a, end])
                readings = read(parts)
                if any("".join(once(words(t))) not in original for t in readings):
                    refined.extend(parts)
                    alone.extend(readings)
                    continue
        refined.append(span)
        alone.append(text)
    return refined, alone


def samples(path, rate, channels):
    import torch

    data = subprocess.check_output(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-i",
            str(path),
            "-map",
            "0:a:0",
            "-ar",
            str(rate),
            "-ac",
            str(channels),
            "-f",
            "f32le",
            "-",
        ]
    )
    return torch.from_numpy(np.frombuffer(data, np.float32).copy())


def key(k):
    k = k.removeprefix("model.")
    for a, b in [
        ("embed_positions.weight", "positional_embedding"),
        ("embed_tokens", "token_embedding"),
        ("encoder.layer_norm", "encoder.ln_post"),
        ("decoder.layer_norm", "decoder.ln"),
        ("layers", "blocks"),
        ("self_attn", "attn"),
        ("encoder_attn", "cross_attn"),
        ("final_layer_norm", "mlp_ln"),
        ("layer_norm", "ln"),
        ("fc1", "mlp.0"),
        ("fc2", "mlp.2"),
        ("q_proj", "query"),
        ("k_proj", "key"),
        ("v_proj", "value"),
        ("out_proj", "out"),
    ]:
        k = k.replace(a, b)
    return k


def recognizer(path, device):
    import whisper

    if path.suffix == ".pt":
        return whisper.load_model(str(path), device=device)
    from safetensors.torch import load_file

    # WanGP ships Hugging Face large-v3 weights without a tokenizer.
    model = whisper.Whisper(
        whisper.model.ModelDimensions(128, 1500, 1280, 20, 32, 51866, 448, 1280, 20, 32)
    )
    model.load_state_dict(
        {key(k): v for k, v in load_file(str(path)).items()}, assign=True
    )
    return model.float().to(device).eval()


def listening_windows(slots, regions):
    """Assign a short overhang to the line, never split one voice across edits."""
    windows = []
    for slot in slots:
        a, b = [round(slot[k] * 16000) for k in ("start", "end")]
        if b - a > 30 * 16000 or slot["end"] - slot["start"] > 30.000001:
            raise ValueError("Whisper window exceeds 30 seconds")
        windows.append(dict(left=a, right=b))
    for i in range(1, len(slots)):
        left, right = windows[i - 1 : i + 1]
        edge = right["left"]
        region = next((r for r in regions if r["start"] < edge < r["end"]), None)
        if not region:
            continue
        prev, current = slots[i - 1 : i + 1]
        if not prev.get("text") and not current.get("text"):
            continue
        split = region["start"] if current.get("text") else region["end"]
        if (
            prev["scene"] != current["scene"]
            or (prev.get("text") and current.get("text"))
            or abs(split - edge) > 9600
            or not left["left"] < split < right["right"]
            or max(split - left["left"], right["right"] - split) > 480000
        ):
            left["boundary_review"] = right["boundary_review"] = True
            # Ignore only the VAD padding when deciding whether a leading
            # interval is independent of the preceding cut.
            if edge - region["start"] > 480:
                right["crosses_start"] = True
        else:
            left["right"] = right["left"] = split
    return windows


def listen(spec, device):
    import whisper
    from silero_vad import get_speech_timestamps, load_silero_vad
    from whisper.tokenizer import TO_LANGUAGE_CODE

    audio = samples(spec["input"], 16000, 1)
    vad = load_silero_vad()
    regions = get_speech_timestamps(
        audio, vad, min_speech_duration_ms=160, speech_pad_ms=30
    )
    windows = listening_windows(spec["slots"], regions)
    gate = spec.get("gate", False)
    model = None

    def decode(code, features):
        return model.decode(
            features,
            whisper.DecodingOptions(
                language=code,
                without_timestamps=True,
                fp16=False,
                sample_len=160,
            ),
        )

    results = []
    for slot, window in zip(spec["slots"], windows, strict=True):
        a, b = window["left"], window["right"]
        spans = [
            [max(a, r["start"]) / 16000, min(b, r["end"]) / 16000]
            for r in regions
            if min(b, r["end"]) - max(a, r["start"]) >= 1600
        ]
        wanted = slot.get("language", "").strip().lower()
        result = dict(
            listen_start=a / 16000,
            listen_end=b / 16000,
            boundary_review=window.get("boundary_review", False),
            spans=spans,
            heard="",
            expected_language=TO_LANGUAGE_CODE.get(wanted, wanted),
        )
        results.append(result)
        if not spans and (gate or not slot.get("text")):
            continue
        if model is None:
            model = recognizer(Path(spec["model"]), device)
            if not model.is_multilingual:
                raise ValueError("Requires multilingual Whisper")
        mel = whisper.log_mel_spectrogram(
            whisper.pad_or_trim(audio[a:b]), model.dims.n_mels
        ).to(device)
        expected = result["expected_language"]
        if gate:
            # Reuse the encoder output for language detection and decoding.
            features = model.encoder(mel.unsqueeze(0))[0]
            lang = expected
            if not lang:
                _, probs = model.detect_language(features)
                lang = max(probs, key=probs.get)
            decoded = decode(lang, features)
            result.update(
                heard=decoded.text,
                language=lang,
                no_speech=round(decoded.no_speech_prob, 4),
                logprob=round(decoded.avg_logprob, 4),
            )
            continue
        _, probs = model.detect_language(mel)
        lang = max(probs, key=probs.get)
        decoded = decode(lang, mel)
        if slot.get("text") and expected in probs and expected != lang:
            result["script_language_heard"] = decode(expected, mel).text
        # Never infer a word boundary from a gap alone. Listen again to the
        # complete remainder without the first voice region.
        if (
            len(spans) >= 2
            and not window.get("crosses_start")
            and spans[1][0] - spans[0][1] >= 0.18
            and len(slot.get("text", "").split()) >= 3
            and len(decoded.text.split()) >= len(slot["text"].split()) + 2
            and expected == lang
        ):
            tail = whisper.log_mel_spectrogram(
                whisper.pad_or_trim(audio[round(spans[0][1] * 16000) : b]),
                model.dims.n_mels,
            ).to(mel)
            check = decode(lang, tail)
            result["tail_check"] = dict(
                start=spans[0][1],
                heard=check.text,
                no_speech=round(check.no_speech_prob, 4),
                logprob=round(check.avg_logprob, 4),
            )
        result.update(
            heard=decoded.text,
            detected_language=lang,
            confidence=round(probs[lang], 4),
            no_speech=round(decoded.no_speech_prob, 4),
            logprob=round(decoded.avg_logprob, 4),
        )

    def recognize(start, end, language):
        segment = audio[round(start * 16000) : round(end * 16000)]
        features = whisper.log_mel_spectrogram(
            whisper.pad_or_trim(segment), model.dims.n_mels
        ).to(device)
        z = decode(language, features)
        return dict(heard=z.text, no_speech=z.no_speech_prob, logprob=z.avg_logprob)

    if gate:
        if not spec.get("allow_extra"):
            size = spec.get("batch_size", 1)
            for slot, row in zip(spec["slots"], results, strict=True):
                row["requested_language"] = slot.get("language", "").strip().lower()
                row["alone"] = []
                if spans := row["spans"]:
                    row["spans"], row["alone"] = refine(
                        spans,
                        lambda parts: fragments(
                            model, device, row["language"], audio, parts, size
                        ),
                        lambda a, b: get_speech_timestamps(
                            audio[a:b],
                            vad,
                            min_speech_duration_ms=160,
                            min_silence_duration_ms=64,
                            speech_pad_ms=30,
                        ),
                    )
        return results
    align_scenes(spec["slots"], results, regions, spec.get("variants", {}), recognize)
    return results


def align_scenes(slots, results, regions, variants, recognize):
    from itertools import groupby

    for _, group in groupby(
        zip(slots, results, strict=True), key=lambda pair: pair[0]["scene"]
    ):
        pairs = list(group)
        lines = [s for s, _ in pairs if s.get("text")]
        languages = {r["expected_language"] for s, r in pairs if s.get("text")}
        if (
            len(lines) < 2
            or len(languages) != 1
            or not any(
                r.get("boundary_review") or (r["spans"] and not s.get("text"))
                for s, r in pairs
            )
        ):
            continue
        language = languages.pop()
        if not language or not any(
            r.get("detected_language") == language for _, r in pairs
        ):
            continue
        a, b = pairs[0][0]["start"], pairs[-1][0]["end"]
        spans = [
            (r["start"] / 16000, r["end"] / 16000)
            for r in regions
            if r["start"] / 16000 < b - 0.03 and r["end"] / 16000 > a + 0.03
        ]
        if not spans or spans[0][0] < a - 0.03 or spans[-1][1] > b + 0.03:
            continue
        chain = align(lines, spans, language, variants, recognize)
        if not chain:
            continue
        matched = iter(chain["lines"])
        for i, (slot, row) in enumerate(pairs):
            row["alignment"] = dict(
                scene_start=a,
                transcript=chain["transcript"],
                line=next(matched) if slot.get("text") else None,
                remove=chain["remove"] if i == 0 else None,
            )


def readings(model, device, language, parts, batch_size):
    """Batch equal windows only. Yield in order so the first exact cut still wins."""
    from itertools import groupby, islice

    import whisper

    options = whisper.DecodingOptions(
        language=language, without_timestamps=True, fp16=False, sample_len=160
    )
    places = model.encoder.positional_embedding
    for seconds, group in groupby(parts, key=lambda item: item[0]):
        while batch := list(islice(group, batch_size)):
            # Whisper normalizes against the maximum of the entire input tensor.
            mels = [
                whisper.log_mel_spectrogram(
                    whisper.pad_or_trim(cut, seconds * 16000), model.dims.n_mels
                )
                for _, cut in batch
            ]
            try:
                model.encoder.positional_embedding = places[: seconds * 50]
                if len(mels) == 1:
                    results = [model.decode(mels[0].to(device), options)]
                else:
                    import torch

                    results = model.decode(torch.stack(mels).to(device), options)
            finally:
                model.encoder.positional_embedding = places
            for result in results:
                yield result.text


def fragments(model, device, language, audio, spans, batch_size):
    """Group short encoder windows by length, then restore VAD order."""
    parts = [
        (
            min(30, int(end - start) + 4),
            i,
            audio[max(0, round((start - 0.1) * 16000)) : round(end * 16000)],
        )
        for i, (start, end) in enumerate(spans)
    ]
    if batch_size > 1:
        parts.sort(key=lambda item: item[0])
    alone = [None] * len(parts)
    cuts = ((seconds, cut) for seconds, _, cut in parts)
    texts = readings(model, device, language, cuts, batch_size)
    for (_, i, _), text in zip(parts, texts, strict=True):
        alone[i] = text
    return alone


def isolate(spec, device):
    """Find speech whose removal leaves exactly the script."""
    from silero_vad import get_speech_timestamps, load_silero_vad
    from whisper.tokenizer import TO_LANGUAGE_CODE

    audio = samples(spec["input"], 16000, 1)
    regions = get_speech_timestamps(
        audio, load_silero_vad(), min_speech_duration_ms=160, speech_pad_ms=30
    )
    spans = [[r["start"] / 16000, r["end"] / 16000] for r in regions]
    script = said(spec["script"])
    wanted = spec["language"].strip().lower()
    language = TO_LANGUAGE_CODE.get(wanted, wanted)
    choices = removals(spans, len(script))
    if not choices:
        return dict(spans=spans, remove=[], heard="")
    model = recognizer(Path(spec["model"]), device)

    def read(parts):
        return readings(model, device, language, parts, spec.get("batch_size", 1))

    if len(choices) > len(spans):
        texts = fragments(
            model, device, language, audio, spans, spec.get("batch_size", 1)
        )
        alone = [said(text) for text in texts]
        choices = ranked(choices, spans, alone, script)

    def candidates():
        for remove in choices:
            cut = audio.clone()
            for start, end in remove:
                cut[round(start * 16000) : round(end * 16000)] = 0
            yield 30, cut

    for remove, heard in zip(choices, read(candidates()), strict=True):
        if said(heard) == script:
            return dict(spans=spans, remove=remove, heard=heard)
    return dict(spans=spans, remove=[], heard="")


def separate(spec, device):
    import soundfile as sf
    import torch
    import yaml
    from audio_separator.separator.uvr_lib_v5.tfc_tdf_v3 import TFC_TDF_net
    from ml_collections import ConfigDict

    config = ConfigDict(yaml.safe_load(Path(spec["yaml"]).read_text(encoding="utf8")))
    model = TFC_TDF_net(config, device)
    model.load_state_dict(
        torch.load(spec["weights"], map_location="cpu", weights_only=True)
    )
    model.to(device).eval()
    index = config.training.instruments.index("Instrumental")
    rate = config.audio.sample_rate
    signal = samples(spec["input"], rate, 2).view(-1, 2).T
    window = config.audio.hop_length * (config.inference.dim_t - 1)
    hop = window // 2
    padded = torch.nn.functional.pad(signal, (hop, window))
    out = torch.zeros_like(padded)
    taper = torch.hann_window(window)
    for start in range(0, padded.size(1) - window + 1, hop):
        stop = start + window
        if not any(
            a * rate < stop - hop and b * rate > start - hop for a, b in spec["ranges"]
        ):
            continue
        stem = model(padded[None, :, start:stop].to(device))[0, index].cpu()
        out[:, start:stop] += stem * taper
    sf.write(
        spec["output"],
        out[:, hop : hop + signal.size(1)].T.numpy(),
        rate,
        subtype="FLOAT",
    )


if __name__ == "__main__":
    import torch

    torch.set_num_threads(4)
    job = json.loads(Path(sys.argv[1]).read_text(encoding="utf8"))
    target = torch.device(
        job.get("device") or ("cuda" if torch.cuda.is_available() else "cpu")
    )
    if target.type == "cuda" and "ranges" not in job:
        torch.backends.cuda.matmul.allow_tf32 = False
        torch.backends.cudnn.allow_tf32 = False
    with torch.inference_mode():
        if "ranges" in job:
            separate(job, target)
        else:
            work = isolate if "script" in job else listen
            Path(job["output"]).write_text(
                json.dumps(work(job, target)), encoding="utf8"
            )
