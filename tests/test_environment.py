import cv2
import numpy as np

from video_factory.qa import visual
from video_factory.storage import read


def test_bad_first_frame(tmp_path, monkeypatch):
    ref = tmp_path / "place.png"
    correct = np.zeros((60, 100, 3), dtype=np.uint8)
    cv2.imwrite(str(ref), correct)
    subject = correct.copy()
    subject[:, 25:75] = 255
    monkeypatch.setattr(
        visual, "frames", lambda *a: enumerate([correct + 160, subject])
    )
    result = read(
        visual.scan(
            tmp_path,
            None,
            2,
            dict(id="one", visual=dict(environment_asset=str(ref))),
            {},
            [],
        )
    )
    assert [f["frames"] for f in result["findings"] if f["check"] == "environment"] == [
        [0, 1]
    ]
