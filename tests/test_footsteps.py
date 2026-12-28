import subprocess

import cv2
import numpy as np

from video_factory.postprocessing import footsteps, gait, media
from video_factory.storage import read

FPS = 30
RATE = 24000
STRIDE = 14
EXPECTED = list(range(STRIDE, 7 * STRIDE, STRIDE))


def walker(i):
    """Alternate between a planted shoe and a raised swinging shoe."""
    phase = np.pi * i / STRIDE
    y = round(94 + 6 * np.cos(2 * phase))
    frame = np.full((200, 320, 3), 35, np.uint8)
    cv2.rectangle(frame, (130, y - 70), (190, y + 25), (170, 160, 130), -1)
    for x, sign in [(144, 1), (176, -1)]:
        lift = max(0, sign * np.sin(phase))
        foot = round(175 - 32 * lift)
        cv2.line(frame, (x, y + 25), (x, foot), (240, 230, 210), 9)
        cv2.circle(frame, (x, foot), 9, (110, 190, 220), -1)
    return frame


def clip(path, stop=7 * STRIDE):
    writer = cv2.VideoWriter(
        str(path), cv2.VideoWriter_fourcc(*"MJPG"), FPS, (320, 200)
    )
    for i in range(7 * STRIDE):
        writer.write(walker(min(i, stop)))
    writer.release()
    return path


def clicks(frames):
    audio = (
        np.random.default_rng(3)
        .normal(0, 0.0005, (7 * STRIDE * RATE // FPS, 2))
        .astype("<f4")
    )
    for i in frames:
        start = i * RATE // FPS
        audio[start : start + 300] += (0.5 * np.hanning(300))[:, None]
    return audio


def test_walker(tmp_path):
    path = clip(tmp_path / "walk.avi")
    found = gait.contacts(path, 0, 7 * STRIDE, FPS)
    assert len(found) == len(EXPECTED)
    assert max(abs(a - b) for a, b in zip(found, EXPECTED)) <= 2


def test_walk_to_stop(tmp_path):
    stop = 5 * STRIDE
    path = clip(tmp_path / "stop.avi", stop=stop)
    found, inferred = gait.detect(path, 0, 7 * STRIDE, FPS)
    assert len(found) >= 3 and found[-1] <= stop + 2
    assert not inferred
    audio = clicks([f + 4 for f in found])
    result, report = footsteps.align(audio, RATE, FPS, 0, found)
    assert report["status"] == "adjusted"
    assert report["onsets_after"][-1] <= stop + 2
    cut = (stop + STRIDE) * RATE // FPS
    assert np.array_equal(result[cut:], audio[cut:])


def test_blurred_walk_and_pause(tmp_path):
    end = 14 * STRIDE
    for pause in (False, True):
        path = tmp_path / f"walk-{pause}.avi"
        writer = cv2.VideoWriter(
            str(path), cv2.VideoWriter_fourcc(*"MJPG"), FPS, (320, 200)
        )
        for i in range(end):
            frame = walker(i)
            if 4 * STRIDE + 4 < i < 9 * STRIDE - 4:
                frame = (
                    walker(5 * STRIDE)
                    if pause
                    else cv2.GaussianBlur(frame, (21, 21), 6)
                )
            writer.write(frame)
        writer.release()
        found, inferred = gait.detect(path, 0, end, FPS)
        assert found[0] <= STRIDE + 2 and found[-1] >= end - STRIDE - 2
        if pause:
            assert not inferred
            assert not any(5 * STRIDE <= i <= 8 * STRIDE for i in found)
        else:
            assert inferred and set(inferred) <= set(found)
            assert len(found) == 13
            assert all(abs(i - n * STRIDE) <= 2 for n, i in enumerate(found, 1))


def test_uncertain_and_aligned(tmp_path):
    path = clip(tmp_path / "still.avi", stop=0)
    assert not gait.contacts(path, 0, 7 * STRIDE, FPS)
    for frames, contacts, status in [
        (EXPECTED, [], "uncertain_contacts"),
        ([f + 2 for f in EXPECTED], EXPECTED, "aligned"),
        ([], EXPECTED, "no_impacts"),
    ]:
        audio = clicks(frames)
        result, report = footsteps.align(audio, RATE, FPS, 0, contacts)
        assert result is audio
        assert report["status"] == status


def test_repeat_and_fades():
    audio = clicks([EXPECTED[0] + 6])
    result, report = footsteps.align(audio, RATE, FPS, 0, EXPECTED)
    assert report["status"] == "adjusted"
    assert report["offsets_after"] == [0] * len(EXPECTED)
    assert result.shape == audio.shape
    assert np.max(np.abs(np.diff(result, axis=0))) < 0.02
    peaks = [result[i * RATE // FPS : i * RATE // FPS + 300].max() for i in EXPECTED]
    assert np.ptp(peaks) > 0.01


def test_surplus_impacts_and_protected_edges():
    contacts = EXPECTED[1:-1]
    audio = clicks([4, 25, 32, 41, 50, 57, 66, 74, 94])
    result, report = footsteps.align(audio, RATE, FPS, 0, contacts)
    assert report["status"] == "adjusted"
    assert report["onsets_after"] == [4, *contacts, 94]
    assert np.array_equal(result[: 21 * RATE // FPS], audio[: 21 * RATE // FPS])
    assert np.array_equal(result[78 * RATE // FPS :], audio[78 * RATE // FPS :])


def test_failed_check_returns_original(monkeypatch):
    audio = clicks([EXPECTED[0] + 5])
    monkeypatch.setattr(footsteps, "relocate", lambda *args: np.zeros_like(audio))
    result, report = footsteps.align(audio, RATE, FPS, 0, EXPECTED)
    assert result is audio
    assert report["status"] == "unsafe_edit"
    assert report["onsets_after"] == report["onsets"]


def test_native_stage(tmp_path):
    from video_factory import postprocessing

    video = clip(tmp_path / "walk.avi")
    original = clicks([f + 5 for f in EXPECTED])
    raw = tmp_path / "audio.f32"
    original.tofile(raw)
    src = media.ff(
        tmp_path / "source.mov",
        "-i",
        video,
        "-f",
        "f32le",
        "-ar",
        RATE,
        "-ac",
        2,
        "-i",
        raw,
        "-c:v",
        "copy",
        "-c:a",
        "pcm_f32le",
    )
    duration = len(original) / RATE
    spec = dict(version=3, source=str(src), mix=dict(native=1))
    slots = [dict(id="a", start=0, end=duration, dialogue=False)]

    def finish():
        return postprocessing.run(
            tmp_path / "film.json", tmp_path / "cache", document=spec, steps=slots
        )

    result = finish()
    (report,) = result["steps"]
    assert report["status"] == "adjusted"
    assert max(abs(x) for x in report["offsets_after"]) <= 2
    assert finish()["steps"] == [report]

    def picture(path):
        return subprocess.check_output(
            [
                "ffmpeg",
                "-v",
                "error",
                "-i",
                str(path),
                "-map",
                "0:v",
                "-c:v",
                "copy",
                "-f",
                "hash",
                "-",
            ]
        )

    assert picture(src) == picture(result["final"])
    slots[0]["end"] = 5 * STRIDE / FPS
    slots.append(dict(id="b", start=slots[0]["end"], end=duration, dialogue=True))
    result = finish()
    assert [r["status"] for r in result["steps"]] == ["adjusted", "dialogue"]
    track = read(result["manifest"])["stages"]["steps"]["path"]
    decoded = subprocess.check_output(
        ["ffmpeg", "-v", "error", "-i", track, "-f", "f32le", "-"]
    )
    cut = round(slots[1]["start"] * RATE)
    assert len(decoded) == original.nbytes
    assert np.array_equal(
        np.frombuffer(decoded, "<f4").reshape(-1, 2)[cut:], original[cut:]
    )


def test_distant_impacts_stay_in_place():
    audio = clicks([4, *EXPECTED[-3:]])
    result, report = footsteps.align(audio, RATE, FPS, 0, EXPECTED[-3:])
    assert result is audio
    assert report["status"] == "unsafe_edit"


def test_untimed_speech_protects_whole_scene():
    from video_factory.planner import step_slots

    action = dict(id="walk", duration_seconds=3, steps=True)
    scene = dict(actions=[action], dialogue=[dict(text="Hello")])
    assert next(step_slots(scene, "script"))["dialogue"]
    scene["dialogue"] = []
    assert next(step_slots(scene, "allow_extra"))["dialogue"]
    assert not next(step_slots(scene, None))["dialogue"]
