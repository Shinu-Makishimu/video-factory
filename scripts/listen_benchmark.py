"""Compare uncached Whisper jobs without touching the original stage."""

import argparse
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from video_factory.postprocessing.media import length
from video_factory.qa import hybrid, speech
from video_factory.storage import environment, read


def differences(a, b, path="$"):
    if type(a) is not type(b):
        yield f"{path}: {a!r} != {b!r}"
    elif isinstance(a, dict):
        for key in sorted(a.keys() | b.keys()):
            if key not in a or key not in b:
                yield f"{path}.{key}: missing on {'left' if key not in a else 'right'}"
            else:
                yield from differences(a[key], b[key], f"{path}.{key}")
    elif isinstance(a, list):
        if len(a) != len(b):
            yield f"{path}: lengths {len(a)} != {len(b)}"
        for i, (x, y) in enumerate(zip(a, b)):
            yield from differences(x, y, f"{path}[{i}]")
    elif a != b:
        yield f"{path}: {a!r} != {b!r}"


def job(path, config, language):
    if path.suffix.lower() == ".json":
        spec = read(path)
        if (
            not isinstance(spec, dict)
            or not ({"slots", "script"} & spec.keys())
            or "ranges" in spec
        ):
            raise ValueError("Expected a worker input spec, not its result")
        src = Path(spec.pop("input"))
        config = dict(config, speech_model=spec.pop("model"))
        for key in ("output", "device", "batch_size"):
            spec.pop(key, None)
    else:
        src = path.resolve()
        unit = dict(id="take", duration_seconds=length(src))
        slots = [dict(slot, language=language) for slot in speech.windows(unit)]
        spec = dict(gate=True, slots=slots)
    return speech.listener(config)[1], src, spec


def run(cfg, src, spec, device, size):
    with TemporaryDirectory() as tmp:
        folder = Path(tmp)
        output = folder / "result.json"
        start = time.monotonic()
        try:
            hybrid.worker(
                folder,
                "benchmark",
                dict(cfg, device=device),
                src,
                output,
                **spec,
                batch_size=size,
            )
            result = read(output)
            speech.validate(result, spec)
            return result
        finally:
            print(f"  {device} batch={size}: {time.monotonic() - start:.3f} s")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", nargs="+", type=Path)
    parser.add_argument("--language", default="", help="Language for raw takes")
    parser.add_argument("--batch-size", type=int, help="Use 1 for scalar CUDA")
    parser.add_argument(
        "--cpu-batch", action="store_true", help="Also compare batched CPU isolation"
    )
    args = parser.parse_args()
    config = environment()
    size = (
        args.batch_size
        if args.batch_size is not None
        else config.get("speech_batch_size", 4)
    )
    if size < 1:
        parser.error("batch size must be positive")
    failed = False
    for path in args.inputs:
        print(path, flush=True)
        try:
            cfg, src, spec = job(path, config, args.language)
            baseline = run(cfg, src, spec, "cpu", 1)
            batch = size if "script" in spec else 1
            targets = ["cpu", "cuda"] if args.cpu_batch and batch > 1 else ["cuda"]
            for device in targets:
                result = run(cfg, src, spec, device, batch)
                changes = list(differences(baseline, result))
                print("  identical" if not changes else "\n".join(changes))
                failed |= bool(changes)
        except Exception as exc:
            print(f"  ERROR: {exc}", file=sys.stderr)
            failed = True
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
