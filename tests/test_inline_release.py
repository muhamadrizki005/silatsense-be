import io
import zipfile

import pytest

from scripts.prepare_inline_release import headless_wheel, verified, digest, prepare
from app.intelligence import dependency_versions
from app.services.processes import child_options
from app.core.config import settings


def test_wheel_patch_is_deterministic_and_preserves_binary():
    source = io.BytesIO()
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("mediapipe/native.so", b"unchanged-native-binary")
        archive.writestr(
            "mediapipe-0.10.35.dist-info/METADATA",
            b"Requires-Dist: opencv-contrib-python\n",
        )
        archive.writestr("mediapipe-0.10.35.dist-info/RECORD", b"")
    raw = source.getvalue()
    result = headless_wheel(raw)
    assert result == headless_wheel(raw)
    with zipfile.ZipFile(io.BytesIO(result)) as archive:
        assert archive.read("mediapipe/native.so") == b"unchanged-native-binary"
        assert b"opencv-contrib-python-headless\n" in archive.read(
            "mediapipe-0.10.35.dist-info/METADATA"
        )
        assert b"sha256=" in archive.read("mediapipe-0.10.35.dist-info/RECORD")


def test_checksum_mismatch_rejected_and_output_outside_cache_rejected(
    tmp_path, monkeypatch
):
    import scripts.prepare_inline_release as release

    monkeypatch.setattr(release, "ROOT", tmp_path)
    assert verified(b"test", digest(b"test")) == b"test"
    with pytest.raises(ValueError, match="SHA-256"):
        verified(b"changed", digest(b"test"))
    with pytest.raises(ValueError, match="fresh output"):
        prepare(
            tmp_path / "outside",
            tmp_path / "pose",
            "0" * 64,
            tmp_path / "coach",
            "0" * 64,
        )


def test_dependency_alias_rejects_two_installed_cv2_providers(monkeypatch):
    monkeypatch.setattr(dependency_versions, "version", lambda _: "4.14.0.94")
    with pytest.raises(ValueError, match="exactly one"):
        dependency_versions.extraction_version("opencv-contrib-python")


def test_children_receive_native_directory_and_runtime_python_path(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(settings, "native_library_root", str(tmp_path))
    env = child_options(1024)["env"]
    assert env["LD_LIBRARY_PATH"].startswith(str(tmp_path.resolve()))
    assert env["PYTHONPATH"]
