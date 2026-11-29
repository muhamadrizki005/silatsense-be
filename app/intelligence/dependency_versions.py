"""Explicit compatibility identity for the tested OpenCV headless distribution."""

from importlib.metadata import PackageNotFoundError, version


def extraction_version(name):
    if name != "opencv-contrib-python":
        return version(name)
    installed = []
    for distribution in ("opencv-contrib-python", "opencv-contrib-python-headless"):
        try:
            installed.append(version(distribution))
        except PackageNotFoundError:
            pass
    if len(installed) != 1:
        raise ValueError("Install exactly one OpenCV contrib distribution")
    # Both wheels expose the same cv2 API. Pin the numeric release in deployment
    # inputs; runtime validation still compares it with the model signature.
    return installed[0]
