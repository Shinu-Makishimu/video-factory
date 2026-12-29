import sys
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from PIL import Image

from video_factory.director import storyboard
from video_factory.director.restore import restore
from video_factory.images import read_image, write_image
from video_factory.qa import segment_worker
from video_factory.storage import read


@pytest.fixture
def scene(tmp_path):
    base = np.full((220, 340, 3), 160, np.uint8)
    base[150:] = 30
    edit = base.copy()
    edit[40:110, 84:170] = (220, 130, 130)  # repainted wall
    edit[45:150, 90:150] = (50, 70, 210)
    edit[150:180, 110:130] = 24  # feet
    edit[80:98, 150:188] = (20, 220, 50)  # held
    edit[161:180, 130:205] = 18  # shadow
    edit[80:120, 245:280] = (40, 70, 80)  # furniture
    mask = np.zeros(base.shape[:2], np.uint8)
    mask[45:150, 90:150] = 255
    mask[150:180, 110:130] = 255
    paths = [tmp_path / f"{name}.png" for name in ("base", "edit", "result")]
    write_image(paths[0], base)
    write_image(paths[1], edit)
    return paths, mask


def test_clean_wall_and_new_objects(scene):
    paths, mask = scene
    assert 0 < restore(*paths, mask) < 0.25
    out = read_image(paths[2])
    assert np.abs(out[60:78, 155:168].astype(int) - 160).max() <= 1
    assert np.all(out[170, 120] == 24)
    assert tuple(out[90, 175]) == (20, 220, 50)
    assert tuple(out[100, 260]) == (40, 70, 80)
    assert 18 < out[170, 140, 0] < 30
    assert np.all(out[170, 200] == 30)


@pytest.mark.parametrize("pixels", [0, 1, 74000])
def test_unusable_mask_keeps_old_restore(scene, pixels, caplog):
    paths, mask = scene
    expected = restore(*paths)
    original = paths[2].read_bytes()
    mask.fill(0)
    mask.flat[:pixels] = 255
    assert restore(*paths, mask) == expected
    assert original == paths[2].read_bytes()
    assert "using colour differences" in caplog.text


def test_soft_union_and_phrase_statistics(tmp_path, monkeypatch):
    class Processor:
        def set_image(self, image):
            assert image.mode == "RGB"
            return {}

        def set_text_prompt(self, phrase, state):
            if phrase == "absent":
                return dict(scores=[])
            values = [[0.25, 0.8, 0]]
            if phrase == "box":
                values = [[0.1, 0.6, 1]]
            masks = Mock()
            alpha = Mock()
            alpha.float().cpu().numpy.return_value = np.array(values)
            masks.amax.return_value = [alpha]
            return dict(scores=np.array([0.7, 0.9]), masks_logits=masks)

    torch = SimpleNamespace(
        set_num_threads=Mock(),
        inference_mode=nullcontext,
        autocast=lambda *_: nullcontext(),
        bfloat16=None,
    )
    monkeypatch.setitem(sys.modules, "torch", torch)
    build = Mock(return_value=Processor())
    monkeypatch.setattr(segment_worker, "processor", build)
    sources = [str(tmp_path / f"{i}.png") for i in range(2)]
    for path in sources:
        Image.new("L", (3, 1)).save(path)
    output = tmp_path / "masks.json"
    segment_worker.run(
        dict(
            input=sources,
            output=output,
            device="cpu",
            model="test",
            phrases=["robot", "box", "absent"],
        )
    )
    build.assert_called_once()
    first, second = read(output)
    assert first["mask"] != second["mask"]
    for row in [first, second]:
        with Image.open(row["mask"]) as image:
            assert np.asarray(image).tolist() == [[64, 204, 255]]
    assert (
        first["phrases"]
        == second["phrases"]
        == [
            dict(phrase="robot", score=0.9, area=1 / 3),
            dict(phrase="box", score=0.9, area=2 / 3),
            dict(phrase="absent", score=0, area=0),
        ]
    )


def test_object_hanging_beside_the_figure_stays(scene):
    paths, mask = scene
    edit = read_image(paths[1])
    edit[100:125, 153:165] = 15
    write_image(paths[1], edit)
    restore(*paths, mask)
    assert np.all(read_image(paths[2])[105:120, 156:162] < 40)


def test_mask_missing_a_character_is_ignored(scene, caplog):
    paths, mask = scene
    restore(*paths)
    expected = paths[2].read_bytes()
    mask[:] = 0
    mask[80:98, 150:188] = 255  # only the held object was found
    restore(*paths, mask)
    assert paths[2].read_bytes() == expected
    assert "ignored" in caplog.text


def test_confidence_is_not_opacity(scene):
    paths, mask = scene
    mask[60:110, 100:140] = 90
    restore(*paths, mask)
    out = read_image(paths[2])
    assert np.all(out[65:105, 105:135] == out[130, 120])


def test_picture_already_on_the_wall_stays(tmp_path):
    rng = np.random.default_rng(3)
    base = np.full((220, 340, 3), 150, np.uint8)
    blocks = rng.integers(90, 200, (10, 8, 3)).astype(np.uint8)
    poster = blocks.repeat(8, 0).repeat(8, 1)
    base[40:120, 240:304] = poster
    edit = base.copy()
    bolder = (poster.astype(float) - 145) * 1.4 + 145
    edit[40:120, 240:304] = bolder.clip(0, 255).astype(np.uint8)
    edit[60:200, 60:120] = (40, 70, 200)
    mask = np.zeros(base.shape[:2], np.uint8)
    mask[60:200, 60:120] = 255
    mask[40:120, 240:304] = 255
    paths = [tmp_path / f"{name}.png" for name in ("base", "edit", "result")]
    write_image(paths[0], base)
    write_image(paths[1], edit)
    restore(*paths, mask)
    out = read_image(paths[2])
    assert np.abs(out[50:110, 250:294].astype(int) - base[50:110, 250:294]).max() <= 2
    assert np.abs(out[130, 90].astype(int) - (40, 70, 200)).max() < 40


def test_end_frame_stands_on_the_empty_set(tmp_path, monkeypatch):
    size = (320, 200)
    colours = dict(room=(150, 150, 150), old=(200, 60, 40), new=(40, 60, 200))

    def figure(left, colour):
        image = Image.new("RGB", size, colours["room"])
        image.paste(colours[colour], (left, 50, left + 60, 180))
        return image

    pictures = [
        Image.new("RGB", size, colours["room"]),
        figure(60, "old"),
        figure(200, "new"),
    ]

    class Provider:
        def submit(self, kind, request, dest, progress):
            path = dest / "opening.png"
            pictures[int(request["prompt"])].save(path)
            return path

    def mask(folder, edited, phrases, config):
        path = folder / "mask.png"
        with Image.open(edited) as image:
            pixels = np.asarray(image.convert("RGB")).astype(int)
        drawn = np.abs(pixels - 150).max(axis=2) > 30
        write_image(path, (drawn * 255).astype(np.uint8))
        return path, "key"

    monkeypatch.setattr(storyboard.segment, "mask", mask)
    frames, _ = storyboard.storyboard(
        Provider(),
        {
            name: dict(base=base, refs=[], check=[], prompt=str(i), phrases=["person"])
            for i, (name, base) in enumerate(
                [("set.room", None), ("a.start", "set.room"), ("a.end", "a.start")]
            )
        },
        size,
        1,
        1,
        tmp_path,
        tmp_path,
        dict(segment_model="sam"),
    )
    out = read_image(frames["a.end"]).astype(int)
    assert np.abs(out[60:170, 40:140] - 150).max() <= 2
    assert np.abs(out[100, 230] - 150).max() > 60


def test_repeated_edit_keeps_the_sharpness_of_the_character(tmp_path):
    rng = np.random.default_rng(5)
    base = np.full((220, 340, 3), 150, np.uint8)
    fur = rng.normal(0, 1, (130, 90, 1))
    mask = np.zeros(base.shape[:2], np.uint8)
    paths = [tmp_path / f"{n}.png" for n in ("base", "before", "edit", "result")]
    write_image(paths[0], base)
    for path, strength in ((paths[1], 8), (paths[2], 24)):
        picture = base.copy()
        picture[40:170, 100:190] = np.clip([70, 90, 60] + fur * strength, 0, 255)
        write_image(path, picture)
    mask[40:170, 100:190] = 255
    restore(paths[0], paths[2], paths[3], mask, before=paths[1])
    out = read_image(paths[3]).astype(float)
    assert out[60:150, 120:170].std(axis=(0, 1)).max() < 12
    restore(paths[0], paths[2], paths[3], mask)
    out = read_image(paths[3]).astype(float)
    assert out[60:150, 120:170].std(axis=(0, 1)).max() > 18
