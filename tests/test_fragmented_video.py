"""Fragmented MP4 sample counts are explicit; OpenCV frame totals can be estimates."""

from pathlib import Path
import struct

import numpy as np
import pytest

from app.intelligence.video_container import fragmented_video_samples
from app.services.video_probe import inspect_video


def box(kind, payload=b""):
    return struct.pack(">I4s", len(payload) + 8, kind) + payload


def track(track_id, handler):
    return box(
        b"trak",
        box(b"tkhd", b"\0" * 12 + struct.pack(">I", track_id))
        + box(b"mdia", box(b"hdlr", b"\0" * 8 + handler)),
    )


def fragment(track_id, count):
    return box(
        b"moof",
        box(
            b"traf",
            box(b"tfhd", b"\0" * 4 + struct.pack(">I", track_id))
            + box(b"trun", b"\0" * 4 + struct.pack(">I", count)),
        ),
    )


def video(path):
    data = box(b"ftyp", b"isom") + box(b"moov", track(1, b"vide") + track(2, b"soun"))
    data += fragment(1, 54) + box(b"mdat", b"media")
    data += fragment(2, 180) + box(b"mdat", b"audio")
    data += fragment(1, 54) + box(b"mdat", b"media")
    path.write_bytes(data)
    return path


def test_sample_count_uses_video_track_and_all_fragments(tmp_path):
    assert fragmented_video_samples(video(tmp_path / "fragmented.mp4")) == 108


def test_normal_mp4_keeps_existing_decoder_count_policy(tmp_path):
    path = tmp_path / "normal.mp4"
    path.write_bytes(box(b"ftyp", b"isom") + box(b"moov") + box(b"mdat", b"media"))
    assert fragmented_video_samples(path) is None


@pytest.mark.parametrize("cut", [1, 5, 10])
def test_truncated_fragmented_container_rejected(tmp_path, cut):
    path = video(tmp_path / "truncated.mp4")
    path.write_bytes(path.read_bytes()[:-cut])
    with pytest.raises(ValueError, match="invalid_video"):
        fragmented_video_samples(path)


def test_fragmented_container_without_video_rejected(tmp_path):
    path = tmp_path / "audio.mp4"
    path.write_bytes(box(b"moov", track(2, b"soun")) + fragment(2, 20))
    with pytest.raises(ValueError, match="invalid_video"):
        fragmented_video_samples(path)


@pytest.mark.parametrize(
    "decoded,seconds,expected",
    [
        (108, 60, None),
        (107, 60, "invalid_video"),
        (0, 60, "invalid_video"),
        (108, 3.5, "video_too_long"),
        (108, 3.6, None),
    ],
)
def test_probe_checks_declared_samples_not_duration_estimate(
    tmp_path, monkeypatch, decoded, seconds, expected
):
    import cv2

    path = video(tmp_path / "fragmented.mp4")

    class Capture:
        def __init__(self, path):
            self.remaining = decoded

        def isOpened(self):
            return True

        def set(self, *args):
            pass

        def get(self, key):
            return {
                cv2.CAP_PROP_FPS: 30,
                cv2.CAP_PROP_FRAME_COUNT: 111,
                cv2.CAP_PROP_FRAME_WIDTH: 1280,
                cv2.CAP_PROP_FRAME_HEIGHT: 720,
            }[key]

        def read(self):
            self.remaining -= 1
            return (
                (True, np.zeros((2, 2, 3), dtype=np.uint8))
                if self.remaining >= 0
                else (False, None)
            )

        def release(self):
            pass

    monkeypatch.setattr(cv2, "VideoCapture", Capture)
    limits = {"seconds": seconds, "long": 3840, "short": 2160}
    if expected:
        with pytest.raises(ValueError, match=expected):
            inspect_video(path, ".mp4", limits)
    else:
        assert inspect_video(path, ".mp4", limits)["durationSeconds"] == 3.6


def test_private_regression_when_download_is_available():
    path = Path(".cache/video-diagnostics/session32.mp4")
    if not path.is_file():
        pytest.skip("Private uploaded regression video is not in Git")
    assert fragmented_video_samples(path) == 108
    assert (
        inspect_video(path, ".mp4", {"seconds": 60, "long": 3840, "short": 2160})[
            "durationSeconds"
        ]
        == 3.6
    )


@pytest.mark.parametrize("decoded", [108, 107])
def test_coach_extraction_uses_declared_fragment_samples(
    tmp_path, monkeypatch, decoded
):
    import cv2
    from app.intelligence.movement_video import extract_video
    from app.intelligence.pose import mediapipe_extractor

    path = video(tmp_path / "fragmented.mp4")
    model = tmp_path / "fixture.task"
    model.write_bytes(b"unit-test model stub")

    class Capture:
        def __init__(self, path):
            self.remaining = decoded

        def isOpened(self):
            return True

        def set(self, *args):
            pass

        def get(self, key):
            return 30 if key == cv2.CAP_PROP_FPS else 111

        def read(self):
            self.remaining -= 1
            return (
                (True, np.zeros((2, 2, 3), dtype=np.uint8))
                if self.remaining >= 0
                else (False, None)
            )

        def release(self):
            pass

    class Extractor:
        def __init__(self, path):
            pass

        def extract(self, image):
            return None

        def close(self):
            pass

    monkeypatch.setattr(cv2, "VideoCapture", Capture)
    monkeypatch.setattr(mediapipe_extractor, "MediaPipePoseExtractor", Extractor)
    if decoded == 108:
        report = extract_video(path, model, max_seconds=3.6)
        assert report["video"]["decodedFrameCount"] == 108
        assert report["video"]["durationSeconds"] == 3.6
    else:
        with pytest.raises(ValueError, match="decoding incomplete"):
            extract_video(path, model)
