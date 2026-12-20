from io import BytesIO
from zipfile import ZipFile

import pytest
from defusedxml.common import DefusedXmlException

from krmount import GPX_DATASETS, MountClient, parse_gpx

PT = b'<trkpt lon="127.01" lat="37"><ele>500</ele></trkpt>'
SEGMENT = b"<trkseg>" + PT * 2 + b"</trkseg>"
TRACK = b"<trk>" + SEGMENT * 2 + b"</trk>"


def test_multiple_tracks_and_segments():
    buf = BytesIO()
    with ZipFile(buf, "w") as z:
        z.writestr("100대명산/가리산/산.GPX", b'<gpx xmlns="urn:gpx">' + TRACK * 2 + b"</gpx>")
        z.writestr("readme.txt", b"")
    first, second = parse_gpx(buf.getvalue())
    assert first.name == "산" and second.mountain_name == "가리산"
    assert first.source_id != second.source_id
    assert [len(seg) for seg in first.segments] == [2, 2]
    point = first.segments[0][0]
    assert (point.lon, point.lat, point.ele) == (127.01, 37, 500)


def test_route_fallback():
    (track,) = parse_gpx(b'<gpx><rte><name>R</name><rtept lat="37" lon="128"/></rte></gpx>')
    assert track.name == "R" and track.mountain_name is None


@pytest.mark.parametrize(
    "data",
    [
        b"<!DOCTYPE gpx><gpx/>",
        b"<html/>",
        b"<gpx/>",
        b'<gpx><rte><rtept lat="nan" lon="128"/></rte></gpx>',
    ],
)
def test_invalid(data):
    with pytest.raises((ValueError, DefusedXmlException)):
        parse_gpx(data)


@pytest.mark.live
@pytest.mark.parametrize("dataset", GPX_DATASETS)
async def test_live_tracks(dataset):
    async with MountClient() as client:
        tracks = await client.tracks(dataset)
    assert tracks and len({t.source_id for t in tracks}) == len(tracks)
    assert all(len(seg) >= 2 for t in tracks for seg in t.segments)
    if dataset == "15098177":
        assert len({t.mountain_name for t in tracks if t.mountain_name}) == 100


def test_archive_point_budget(monkeypatch):
    buf = BytesIO()
    with ZipFile(buf, "w") as z:
        for name in ("one.gpx", "two.gpx"):
            z.writestr(name, b"<gpx>" + TRACK + b"</gpx>")
    monkeypatch.setattr("krmount.gpx._MAX_POINTS", 8)
    assert len(parse_gpx(buf.getvalue())) == 2
    monkeypatch.setattr("krmount.gpx._MAX_POINTS", 7)
    with pytest.raises(ValueError, match="누적"):
        parse_gpx(buf.getvalue())


def test_track_precedence_even_when_empty():
    route = b'<rte><rtept lat="37" lon="128"/></rte>'
    assert len(parse_gpx(b"<gpx>" + TRACK + route + b"</gpx>")) == 1
    with pytest.raises(ValueError, match="경로 없음"):
        parse_gpx(b"<gpx><trk/>" + route + b"</gpx>")
