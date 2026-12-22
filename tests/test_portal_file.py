from io import BytesIO
from zipfile import ZipFile

import httpx
import pytest

from krmount import GPX_DATASETS, MountClient, PortalFile

DATASET = "15098177"
CURRENT = "FILE_000000009999999"


def metadata(**changes):
    value = {
        "status": True,
        "atchFileId": CURRENT,
        "fileDetailSn": "1",
        "dataSetFileDetailInfo": {"publicDataPk": DATASET, "dataNm": " 산림청 100대명산_20220112 "},
    }
    return {**value, **changes}


def archive():
    buf = BytesIO()
    with ZipFile(buf, "w") as z:
        z.writestr("a.gpx", b'<gpx><rte><rtept lat="37" lon="128"/></rte></gpx>')
    return buf.getvalue()


async def test_download_uses_the_current_file():
    seen = []

    def handler(request):
        seen.append(request.url)
        if request.url.path == "/tcs/dss/selectFileDataDownload.do":
            return httpx.Response(200, json=metadata())
        return httpx.Response(200, content=archive())

    async with MountClient(transport=httpx.MockTransport(handler)) as c:
        file = await c.current_file(DATASET)
        assert (file.dataset_id, file.file_id, file.title) == (
            DATASET,
            CURRENT,
            "산림청 100대명산_20220112",
        )
        assert await c.download(DATASET) == archive()
    assert GPX_DATASETS[DATASET] != CURRENT
    lookup, _, download = seen
    assert lookup.params["publicDataPk"] == DATASET and lookup.params["publicDataDetailPk"] == ""
    assert download.path == "/cmm/cmm/fileDownload.do"
    assert download.params["atchFileId"] == CURRENT


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="<html>점검</html>"),
        httpx.Response(200, json=[]),
        httpx.Response(200, json=metadata(status=False)),
        httpx.Response(200, json=metadata(atchFileId=None)),
        httpx.Response(200, json=metadata(atchFileId="../FILE_000000009999999")),
        httpx.Response(200, json=metadata(fileDetailSn="2")),
        httpx.Response(200, json=metadata(dataSetFileDetailInfo=None)),
        httpx.Response(
            200, json=metadata(dataSetFileDetailInfo={"publicDataPk": "1", "dataNm": "다른 자료"})
        ),
        httpx.Response(
            200, json=metadata(dataSetFileDetailInfo={"publicDataPk": DATASET, "dataNm": " "})
        ),
    ],
)
async def test_bad_metadata_never_falls_back_to_the_old_file(response):
    paths = []

    def handler(request):
        paths.append(request.url.path)
        return response

    async with MountClient(transport=httpx.MockTransport(handler)) as c:
        with pytest.raises(ValueError, match="포털 파일 정보 오류"):
            await c.download(DATASET)
    assert paths == ["/tcs/dss/selectFileDataDownload.do"]


async def test_lookup_http_error_and_size_limit():
    async with MountClient(transport=httpx.MockTransport(lambda _: httpx.Response(503))) as c:
        with pytest.raises(httpx.HTTPStatusError):
            await c.download(DATASET)
    big = httpx.Response(200, content=b" " * (1024**2 + 1))
    async with MountClient(transport=httpx.MockTransport(lambda _: big)) as c:
        with pytest.raises(ValueError, match="크기 초과"):
            await c.current_file(DATASET)


async def test_download_of_a_given_file_keeps_its_id():
    """조회할 때마다 파일이 바뀌어도 기록한 ID의 내용을 받는다."""
    ids = iter(f"FILE_{n:015d}" for n in range(1, 9))
    paths = []

    def handler(request):
        paths.append(request.url.path)
        if request.url.path.endswith("selectFileDataDownload.do"):
            return httpx.Response(200, json=metadata(atchFileId=next(ids)))
        return httpx.Response(
            200, content=b"PK\x03\x04" + request.url.params["atchFileId"].encode()
        )

    async with MountClient(transport=httpx.MockTransport(handler)) as c:
        file = await c.current_file(DATASET)
        assert (await c.download(DATASET, file=file))[4:].decode() == file.file_id
        assert len(paths) == 2
        for bad in (PortalFile("15098179", file.file_id, ""), PortalFile(DATASET, "x", "")):
            with pytest.raises(ValueError, match="잘못된 파일 ID"):
                await c.download(DATASET, file=bad)
    assert len(paths) == 2


async def test_tracks_of_a_given_file_does_not_look_it_up_again():
    paths = []

    def handler(request):
        paths.append((request.url.path, request.url.params["atchFileId"]))
        return httpx.Response(200, content=archive())

    async with MountClient(transport=httpx.MockTransport(handler)) as c:
        (track,) = await c.tracks(DATASET, file=PortalFile(DATASET, CURRENT, "제목"))
    assert track.member == "a.gpx"
    assert paths == [("/cmm/cmm/fileDownload.do", CURRENT)]


async def test_download_limit_is_not_the_metadata_limit():
    big = b"PK\x03\x04" + bytes(2 * 1024**2)

    def handler(request):
        if request.url.path.endswith("selectFileDataDownload.do"):
            return httpx.Response(200, json=metadata())
        return httpx.Response(200, content=big)

    async with MountClient(transport=httpx.MockTransport(handler)) as c:
        assert await c.download(DATASET) == big


async def test_unknown_dataset_is_not_requested():
    def handler(_):
        raise AssertionError("요청하면 안 된다")

    async with MountClient(transport=httpx.MockTransport(handler)) as c:
        with pytest.raises(KeyError):
            await c.current_file("1")


@pytest.mark.live
@pytest.mark.parametrize("dataset", GPX_DATASETS)
async def test_live_current_file(dataset):
    """실패하면 공급자가 자료를 다시 올린 것이다. 새 파일을 검증하고 카탈로그의 ID를 고친다."""
    async with MountClient() as client:
        assert (await client.current_file(dataset)).file_id == GPX_DATASETS[dataset]
