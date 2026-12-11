"""Prepare an ignored, reproducible Linux x86_64 deployment with verified models.

No secrets or environment files are copied. Use Vercel's automatic installer.
"""

import argparse
import base64
import csv
import hashlib
import io
import json
from pathlib import Path
import shutil
import tarfile
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
WHEEL = "mediapipe-0.10.35-py3-none-manylinux_2_28_x86_64.whl"
WHEEL_SHA = "db9a579df48cffe9570cd3e93f6a5d2dd089a1103b846c60c5b5de8a21c38db0"
NATIVE = {
    "libegl1": (
        "libEGL.so.1",
        "4a35c0e925e15a076e7ce11d7c76f8ecb16615fc347c2c09afa4c205a7ca8ec4",
    ),
    "libgles2": (
        "libGLESv2.so.2",
        "d69a414b91f420531e813b08a8b48e594312b29a3b666aa584f221ec19b07346",
    ),
    "libglvnd0": (
        "libGLdispatch.so.0",
        "6956d8be93b160b439a043141a061adfd54561d877423a956ace84d2fb3bfb4e",
    ),
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def verified(data, checksum):
    if len(checksum) != 64 or digest(data) != checksum:
        raise ValueError("Artifact SHA-256 does not match")
    return data


def download(url, checksum):
    with urllib.request.urlopen(url, timeout=120) as response:
        return verified(response.read(), checksum)


def headless_wheel(raw):
    """Change the declared cv2 provider, preserving every native binary byte."""
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    metadata = next(n for n in files if n.endswith(".dist-info/METADATA"))
    record = next(n for n in files if n.endswith(".dist-info/RECORD"))
    old = b"Requires-Dist: opencv-contrib-python\n"
    if files[metadata].count(old) != 1:
        raise ValueError("Unexpected upstream dependency metadata")
    files[metadata] = files[metadata].replace(
        old, b"Requires-Dist: opencv-contrib-python-headless\n"
    )
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    for name in sorted(files):
        if name != record:
            data = files[name]
            writer.writerow(
                [
                    name,
                    "sha256="
                    + base64.urlsafe_b64encode(hashlib.sha256(data).digest())
                    .rstrip(b"=")
                    .decode(),
                    len(data),
                ]
            )
    writer.writerow([record, "", ""])
    files[record] = buffer.getvalue().encode()
    result = io.BytesIO()
    with zipfile.ZipFile(result, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, files[name])
    return result.getvalue()


def native_files(deb, soname):
    """Read verified Debian ar/tar bytes without extracting paths to disk."""
    if deb[:8] != b"!<arch>\n":
        raise ValueError("Invalid Debian package")
    offset = 8
    while offset + 60 <= len(deb):
        header = deb[offset : offset + 60]
        size = int(header[48:58])
        name = header[:16].decode().strip().rstrip("/")
        data = deb[offset + 60 : offset + 60 + size]
        offset += 60 + size + size % 2
        if name.startswith("data.tar"):
            if name.endswith(".zst"):
                import zstandard

                with zstandard.ZstdDecompressor().stream_reader(
                    io.BytesIO(data)
                ) as stream:
                    data = stream.read()
            with tarfile.open(fileobj=io.BytesIO(data)) as archive:
                library = next(
                    m for m in archive.getmembers() if Path(m.name).name == soname
                )
                license_file = next(
                    m for m in archive.getmembers() if m.name.endswith("/copyright")
                )
                return archive.extractfile(library).read(), archive.extractfile(
                    license_file
                ).read()
    raise ValueError("Debian package lacks data archive")


def prepare(output, pose, pose_sha, coach, coach_sha):
    output = output.resolve()
    cache = (ROOT / ".cache").resolve()
    if not output.is_relative_to(cache) or output == cache or output.exists():
        raise ValueError("Choose a fresh output directory beneath repository .cache")
    pose_bytes = verified(pose.read_bytes(), pose_sha)
    coach_bytes = verified(coach.read_bytes(), coach_sha)
    from app.services.coach_analysis import load_reference

    reference = load_reference(coach, coach_sha)
    if reference["extractionSignature"]["poseModelSha256"] != pose_sha:
        raise ValueError("Reference requires a different pose model")
    lock = (ROOT / "requirements-lock.txt").read_text()
    for name, version in reference["extractionSignature"]["versions"].items():
        if f"{name}=={version}\n" not in lock:
            raise ValueError(
                "Reference dependency signature does not match release lock"
            )
    if (
        "mediapipe==0.10.35\n" not in lock
        or "opencv-contrib-python==4.14.0.94\n" not in lock
    ):
        raise ValueError("Review native compatibility before changing pinned versions")
    with urllib.request.urlopen(
        "https://pypi.org/pypi/mediapipe/0.10.35/json", timeout=30
    ) as response:
        entry = next(x for x in json.load(response)["urls"] if x["filename"] == WHEEL)
    original = download(entry["url"], WHEEL_SHA)
    patched = headless_wheel(original)
    libraries = {}
    for package, (soname, checksum) in NATIVE.items():
        url = f"https://archive.ubuntu.com/ubuntu/pool/main/libg/libglvnd/{package}_1.4.0-1_amd64.deb"
        libraries[package] = native_files(download(url, checksum), soname)
    output.mkdir(parents=True)
    for name in ("app", "scripts"):
        shutil.copytree(
            ROOT / name,
            output / name,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
    assets = output / "runtime_assets"
    assets.mkdir()
    (assets / "pose.task").write_bytes(pose_bytes)
    (assets / "coach.json").write_bytes(coach_bytes)
    (assets / WHEEL).write_bytes(patched)
    for package, (library, license_text) in libraries.items():
        (assets / NATIVE[package][0]).write_bytes(library)
        (assets / (package + "-copyright.txt")).write_bytes(license_text)
    manifest = {
        "upstreamMediaPipeSha256": WHEEL_SHA,
        "patchedWheelSha256": digest(patched),
        "nativePackageSha256": {k: v[1] for k, v in NATIVE.items()},
        "poseSha256": pose_sha,
        "coachSha256": coach_sha,
    }
    (assets / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    lock = lock.replace("mediapipe==0.10.35", f"./runtime_assets/{WHEEL}").replace(
        "opencv-contrib-python==", "opencv-contrib-python-headless=="
    )
    (output / "requirements.txt").write_text(lock)
    (output / ".python-version").write_text("3.12\n")
    (output / ".vercelignore").write_text(".env*\n**/__pycache__/\n**/*.pyc\n")
    config = {
        "installCommand": None,
        "crons": json.loads((ROOT / "vercel.json").read_text())["crons"],
        "functions": {"app/main.py": {"maxDuration": 300, "memory": 2048}},
        "env": {
            "UPLOAD_ANALYSIS_EXECUTION": "queued",
            "POSE_MODEL_PATH": "runtime_assets/pose.task",
            "POSE_MODEL_SHA256": pose_sha,
            "COACH_REFERENCE_MODEL_PATH": "runtime_assets/coach.json",
            "COACH_REFERENCE_SHA256": coach_sha,
            "NATIVE_LIBRARY_ROOT": "runtime_assets",
            "INLINE_ANALYSIS_TIMEOUT_SECONDS": "240",
        },
    }
    (output / "vercel.json").write_text(json.dumps(config, indent=2) + "\n")
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("output", "pose-model", "coach-model"):
        parser.add_argument("--" + name, type=Path, required=True)
    for name in ("pose-sha256", "coach-sha256"):
        parser.add_argument("--" + name, required=True)
    args = parser.parse_args()
    prepare(
        args.output,
        args.pose_model,
        args.pose_sha256,
        args.coach_model,
        args.coach_sha256,
    )
    print(
        "Prepared verified release; execution defaults to queued. Keep output private."
    )


if __name__ == "__main__":
    main()
