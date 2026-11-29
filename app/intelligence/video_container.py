"""Read declared video sample counts for fragmented ISO BMFF without loading media."""

import struct


def _boxes(source, start, end):
    while start < end:
        if end - start < 8:
            raise ValueError("invalid_video")
        source.seek(start)
        header = source.read(8)
        if len(header) != 8:
            raise ValueError("invalid_video")
        size, kind = struct.unpack(">I4s", header)
        header_size = 8
        if size == 1:
            extended = source.read(8)
            if len(extended) != 8:
                raise ValueError("invalid_video")
            size = struct.unpack(">Q", extended)[0]
            header_size = 16
        elif size == 0:
            size = end - start
        if size < header_size or start + size > end:
            raise ValueError("invalid_video")
        yield kind, start + header_size, start + size
        start += size


def _field(source, start, end, offset, size):
    if start + offset + size > end:
        raise ValueError("invalid_video")
    source.seek(start + offset)
    value = source.read(size)
    if len(value) != size:
        raise ValueError("invalid_video")
    return value


def fragmented_video_samples(path):
    """Return trun count for a single video track, or None for regular MP4.

    OpenCV estimates FRAME_COUNT from container duration for fragmented MP4;
    audio duration and timestamp offsets can make that estimate too large.
    Explicit trun counts still detect short decodes and truncated box payloads.
    """
    with path.open("rb") as source:
        source.seek(0, 2)
        top = list(_boxes(source, 0, source.tell()))
        if not any(kind == b"moof" for kind, _, _ in top):
            return None
        video_tracks = []
        for kind, start, end in top:
            if kind != b"moov":
                continue
            for kind, start, end in _boxes(source, start, end):
                if kind != b"trak":
                    continue
                track_id, is_video = None, False
                for kind, start, end in _boxes(source, start, end):
                    if kind == b"tkhd":
                        version = _field(source, start, end, 0, 1)[0]
                        if version not in (0, 1):
                            raise ValueError("invalid_video")
                        track_id = int.from_bytes(
                            _field(source, start, end, 20 if version else 12, 4), "big"
                        )
                    elif kind == b"mdia":
                        for kind, start, end in _boxes(source, start, end):
                            if kind == b"hdlr":
                                is_video = _field(source, start, end, 8, 4) == b"vide"
                if is_video and track_id is not None:
                    video_tracks.append(track_id)
        if not video_tracks:
            raise ValueError("invalid_video")
        # Multiple video tracks need an explicit decoder stream selection policy.
        if len(video_tracks) != 1:
            raise ValueError("invalid_video")
        total = 0
        for kind, start, end in top:
            if kind != b"moof":
                continue
            for kind, start, end in _boxes(source, start, end):
                if kind != b"traf":
                    continue
                track_id, samples = None, 0
                for kind, start, end in _boxes(source, start, end):
                    if kind == b"tfhd":
                        track_id = int.from_bytes(
                            _field(source, start, end, 4, 4), "big"
                        )
                    elif kind == b"trun":
                        samples += int.from_bytes(
                            _field(source, start, end, 4, 4), "big"
                        )
                if track_id == video_tracks[0]:
                    total += samples
        if total <= 0:
            raise ValueError("invalid_video")
        return total
