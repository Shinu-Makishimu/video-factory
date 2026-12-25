"""Single visible singer, fixed or tracked face context and mouth rectangle."""

from math import ceil

from video_factory.postprocessing import generate, media, talk


def validate(lip, w, h):
    x, y, size = lip["face"]
    u, v, a, b = lip["mouth"]
    if (
        max(x + size - w, y + size - h) > 0
        or min(a, b, size) < 2
        or not (x <= u and y <= v and u + a <= x + size and v + b <= y + size)
        or any(n % 2 for n in [x, y, size, u, v, a, b])
    ):
        raise ValueError("Use even pixel coordinates and a mouth inside the face crop")


def perform(folder, src, wav, lip):
    duration, fps, w, h, _ = media.info(src)
    validate(lip, w, h)
    x, y, size = lip["face"]
    u, v, a, b = lip["mouth"]
    frames = max(33, 4 * ceil((duration * 25 - 1) / 4) + 1)
    side = lip.get("resolution", 384)
    if lip.get("tracked"):
        from .regions import tracked

        return tracked(
            folder,
            src,
            [x, y, size, size],
            lip["mouth"],
            0,
            duration,
            side,
            lambda guide: perform(
                folder,
                guide,
                wav,
                dict(
                    lip,
                    tracked=False,
                    face=[0, 0, side],
                    mouth=[0, 0, side, side],
                    guide_only=True,
                ),
            ),
        )
    guide = media.ff(
        folder / "face.mp4",
        "-i",
        src,
        "-an",
        "-vf",
        f"crop={size}:{size}:{x}:{y},scale={side}:{side},fps=25,tpad=stop_mode=clone:stop_duration=2",
        "-frames:v",
        frames,
        "-crf",
        12,
    )
    audio = media.ff(folder / "guide.wav", "-i", wav, "-af", "apad", "-t", frames / 25)
    settings = talk(lip, side, side, frames)
    settings.update(
        overrides=f"memory_profile={lip.get('memory_profile', 5)}",
        video_guide=guide,
        video_prompt_type="GUV",
        audio_guide=audio,
        denoising_strength=lip.get("strength", 0.65),
    )
    generated = generate(folder, settings, True)
    seconds, rate, gw, gh, _ = media.info(generated)
    if lip.get("guide_only") and (seconds + 0.04 < duration or rate != 25 or gw != gh):
        from .regions import AlignmentError

        raise AlignmentError("Invalid performance timing or geometry")
    if seconds + 0.04 < duration or rate != 25 or gw != gh:
        raise ValueError("Unexpected InfiniteTalk guide timing or shape")
    if lip.get("guide_only"):
        return generated
    graph = (
        f"[1:v]fps={fps},scale={size}:{size},crop={a}:{b}:{u - x}:{v - y},format=yuva420p,"
        f"geq=lum='lum(X,Y)':cb='cb(X,Y)':cr='cr(X,Y)':a='255*clip(min(min(X,W-1-X),min(Y,H-1-Y))/6,0,1)'[mouth];"
        f"[0:v][mouth]overlay={u}:{v}:eof_action=pass[out]"
    )
    return media.ff(
        folder / "performance.mp4",
        "-i",
        src,
        "-i",
        generated,
        "-filter_complex",
        graph,
        "-map",
        "[out]",
        "-an",
        "-crf",
        0,
    )
