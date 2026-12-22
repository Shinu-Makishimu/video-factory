"""Master validation and frame-accurate clip assembly."""

from fractions import Fraction

from video_factory.postprocessing.media import ff, probe


def single(plan):
    units = plan["units"]
    if len(units) != 1 or units[0]["transition"] != "cut":
        raise ValueError("Expected one scene with a cut.")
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


def last_frame(folder, video, index):
    return ff(
        folder / "last.png",
        "-i",
        video,
        "-vf",
        f"select=eq(n\\,{index})",
        "-frames:v",
        1,
        "-update",
        1,
    )


def join(folder, videos, clips):
    """Trim padding and repeated boundary frames before concatenating PCM and video."""
    args = []
    filters = []
    streams = []
    audio = clips[0]["native_audio"]
    for i, (video, clip) in enumerate(zip(videos, clips, strict=True)):
        args.extend(["-i", video])
        start = int(clip["previous_frame"])
        end = start + clip["keep_frames"]
        samples = 48000 // clip["settings"]["force_fps"]
        filters.append(
            f"[{i}:v]trim=start_frame={start}:end_frame={end},setpts=PTS-STARTPTS,setsar=1[v{i}]"
        )
        if audio:
            filters.append(
                f"[{i}:a]aresample=48000,aformat=channel_layouts=stereo,apad,atrim=start_sample={start * samples}:end_sample={end * samples},asetpts=N/SR/TB[a{i}]"
            )
        streams.append(f"[v{i}]" + (f"[a{i}]" if audio else ""))
    filters.append(
        "".join(streams)
        + f"concat=n={len(clips)}:v=1:a={int(audio)}[v]"
        + ("[a]" if audio else "")
    )
    return ff(
        folder / "joined.mov",
        *args,
        "-filter_complex",
        ";".join(filters),
        "-map",
        "[v]",
        *(["-map", "[a]", "-c:a", "pcm_s16le"] if audio else ["-an"]),
        "-c:v",
        "libx264",
        "-crf",
        16,
        "-pix_fmt",
        "yuv420p",
    )
