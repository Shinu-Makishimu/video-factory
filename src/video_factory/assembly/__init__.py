"""Boundary between the current single-shot export and future episode assembly."""

from fractions import Fraction

from video_factory.postprocessing.media import probe


def single(plan):
    units = plan["units"]
    if len(units) != 1 or units[0]["transition"] != "cut":
        raise ValueError(
            "Only one scene with a cut can be rendered. Episode assembly is pending."
        )
    return units[0]


def validate_master(path, request):
    settings = request["settings"]
    _, video, data = probe(path)
    if (
        int(video.get("nb_frames", 0)) != settings["video_length"]
        or Fraction(video["avg_frame_rate"]) != settings["force_fps"]
        or f"{video['width']}x{video['height']}" != settings["resolution"]
    ):
        raise ValueError("Provider returned unexpected frame count, FPS or resolution")
    if request["native_audio"] and not any(
        s["codec_type"] == "audio" for s in data["streams"]
    ):
        raise ValueError("Missing native audio")
