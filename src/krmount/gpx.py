"""압축 파일을 디스크에 풀지 않고 GPX의 원래 트랙·구간을 읽는다."""

from __future__ import annotations

import math
from collections.abc import Iterator
from dataclasses import dataclass
from io import BytesIO
from pathlib import PurePosixPath
from xml.etree.ElementTree import Element
from zipfile import ZipFile, is_zipfile

from defusedxml.ElementTree import fromstring

_MAX_POINTS = 4_000_000
_MAX_MEMBER = 24 * 1024**2
_MAX_TOTAL = 640 * 1024**2
MAX_DOWNLOAD = 64 * 1024**2


@dataclass(frozen=True, slots=True)
class Point:
    lon: float
    lat: float
    ele: float | None


@dataclass(frozen=True, slots=True)
class Track:
    source_id: str
    name: str
    member: str
    segments: tuple[tuple[Point, ...], ...]

    @property
    def mountain_name(self) -> str | None:
        parts = PurePosixPath(self.member).parts
        return parts[1] if len(parts) == 3 and parts[0] == "100대명산" else None


def _point(node: Element) -> Point:
    lon = float(node.get("lon", "nan"))
    lat = float(node.get("lat", "nan"))
    if not (-180 <= lon <= 180 and -90 <= lat <= 90):
        raise ValueError("잘못된 GPX 경위도")
    text = node.findtext("{*}ele")
    ele = float(text) if text and text.strip() else None
    return Point(lon, lat, ele if ele is not None and math.isfinite(ele) else None)


def _tracks(data: bytes, member: str, remaining: int) -> Iterator[Track]:
    root: Element = fromstring(data, forbid_dtd=True)
    if root.tag.rsplit("}", 1)[-1] != "gpx":
        raise ValueError(f"GPX 형식이 아님: {member}")
    tracks = root.findall("{*}trk")
    for index, node in enumerate(tracks or root.findall("{*}rte"), 1):
        groups = node.findall("{*}trkseg") if tracks else [node]
        tag = "{*}trkpt" if tracks else "{*}rtept"
        segments = []
        for group in groups:
            points = group.findall(tag)
            remaining -= len(points)
            if remaining < 0:
                raise ValueError("GPX 누적 점 수 초과")
            if points:
                segments.append(tuple(_point(p) for p in points))
        if segments:
            name = (node.findtext("{*}name") or "").strip() or PurePosixPath(member).stem
            yield Track(f"{member}#{index}", name, member, tuple(segments))


def iter_gpx(data: bytes) -> Iterator[Track]:
    """GPX 단일 문서 또는 ZIP을 한 파일씩 읽는다. 빈 트랙은 제외한다."""
    if len(data) > MAX_DOWNLOAD:
        raise ValueError("다운로드 크기 초과")
    stream = BytesIO(data)
    if not is_zipfile(stream):
        if len(data) > _MAX_MEMBER:
            raise ValueError("GPX 크기 초과")
        yield from _tracks(data, "track.gpx", _MAX_POINTS)
        return
    with ZipFile(stream, metadata_encoding="cp949") as archive:
        members = [m for m in archive.infolist() if m.filename.lower().endswith(".gpx")]
        if not members or len(members) > 10000 or sum(m.file_size for m in members) > _MAX_TOTAL:
            raise ValueError("GPX 파일 수 또는 전체 크기 오류")
        seen: set[str] = set()
        remaining = _MAX_POINTS
        for member in members:
            if member.file_size > _MAX_MEMBER or member.filename in seen:
                raise ValueError("GPX 크기 초과 또는 중복 파일")
            seen.add(member.filename)
            for track in _tracks(archive.read(member), member.filename, remaining):
                remaining -= sum(map(len, track.segments))
                yield track


def parse_gpx(data: bytes) -> tuple[Track, ...]:
    tracks = tuple(iter_gpx(data))
    if not tracks:
        raise ValueError("GPX 경로 없음")
    return tracks
