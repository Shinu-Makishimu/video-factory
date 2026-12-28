"""Measure the decoded sample clock, including MP3 priming and padding."""

import json
import subprocess
from pathlib import Path

from video_factory.postprocessing import media


def measure(path, *, check_format=False):
    if path.suffix.lower() not in {".mp3", ".wav"}:
        raise ValueError("Use an MP3 or WAV master")
    try:
        return decoded_length(path, check_format=check_format)
    except subprocess.CalledProcessError as exc:
        raise ValueError(f"Cannot decode soundtrack {path}") from exc


def decoded_length(path, *, check_format=False):
    metadata = json.loads(
        subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "a:0",
                "-show_entries",
                "stream=sample_rate,channels:format=format_name",
                "-of",
                "json",
                str(path),
            ]
        )
    )
    if check_format and metadata["format"]["format_name"] != path.suffix[1:].lower():
        raise ValueError("Expected WAV or MP3 matching the file extension")
    streams = metadata["streams"]
    if not streams or streams[0]["channels"] not in (1, 2):
        raise ValueError("Expected mono or stereo soundtrack")
    rate = int(streams[0]["sample_rate"])
    with subprocess.Popen(
        [
            "ffmpeg",
            "-v",
            "error",
            "-xerror",
            "-i",
            str(path),
            "-map",
            "0:a:0",
            "-f",
            "s16le",
            "-",
        ],
        stdout=subprocess.PIPE,
    ) as proc:
        size = sum(len(chunk) for chunk in iter(lambda: proc.stdout.read(1048576), b""))
        if proc.wait() or not size:
            raise ValueError("Invalid soundtrack")
    return rate, size // (2 * streams[0]["channels"])


def interval(folder, source, start, end):
    return media.ff(
        folder / "interval.wav",
        "-i",
        source,
        "-map",
        "0:a:0",
        "-af",
        f"atrim=start_sample={start}:end_sample={end},asetpts=N/SR/TB",
        "-c:a",
        "pcm_s24le",
    )


def pcm_hash(path: Path):
    return subprocess.check_output(
        [
            "ffmpeg",
            "-v",
            "error",
            "-xerror",
            "-i",
            str(path),
            "-map",
            "0:a:0",
            "-c:a",
            "pcm_s24le",
            "-f",
            "hash",
            "-",
        ],
        text=True,
    ).strip()
