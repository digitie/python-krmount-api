import traceback

import httpx
import pytest

from krmount import MountClient, MountError, PageMismatchError, RecordPage

DATASET = "15097953"
KEY = "mock-key"


def client(handler):
    return MountClient(service_key=KEY, transport=httpx.MockTransport(handler))


def server(total, *, fail=None, seen=None, short=None, cap=None):
    """`fail`은 {페이지: 한 번만 줄 응답 코드 또는 예외}, `short`는 한 건 적게 주는 페이지,
    `cap`은 서버가 낮춰 적용하는 페이지 크기."""
    fail = dict(fail or {})

    def handler(request):
        page = int(request.url.params["pageNo"])
        size = min(int(request.url.params["numOfRows"]), cap or 9999)
        if seen is not None:
            seen.append(page)
        problem = fail.pop(page, None)
        if isinstance(problem, Exception):
            raise problem
        if problem:
            return httpx.Response(problem)
        ids = range((page - 1) * size, min(page * size, total))
        rows = [{"poiId": i} for i in ids][: size - 1 if page == short else size]
        body = {"items": rows, "pageNo": page, "totalCount": total}
        return httpx.Response(200, json={"header": {"resultCode": "0"}, "body": body})

    return client(handler)


async def collect(c, **options):
    """README의 이어받기 예제와 같은 순서."""
    pages = []
    for _ in range(5):
        try:
            async for page in c.iter_pages(DATASET, after=pages[-1] if pages else None, **options):
                pages.append(page)
            return pages
        except MountError as error:
            if not error.retryable:
                raise
    raise AssertionError("끝나지 않음")


class Broken(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b'{"header"'
        raise httpx.RemoteProtocolError(KEY)


@pytest.mark.parametrize(
    ("problem", "status", "retryable"),
    [(code, code, True) for code in (408, 425, 429, 500, 502, 503, 504)]
    + [(code, code, False) for code in (302, 400, 403, 404, 501, 505)]
    + [
        (error(f"serviceKey={KEY}"), None, True)
        for error in (httpx.ReadTimeout, httpx.ConnectError, httpx.RemoteProtocolError)
    ],
)
async def test_failure_tells_page_status_and_retryable(problem, status, retryable):
    pages = []
    async with server(5, fail={2: problem}) as c:
        with pytest.raises(MountError) as exc:
            async for page in c.iter_pages(DATASET, page_size=2):
                pages.append(page)
    assert [(p.number, p.total, p.received) for p in pages] == [(1, 5, 2)]
    error = exc.value
    assert (error.page, error.status_code, error.retryable) == (2, status, retryable)
    assert KEY not in "".join(traceback.format_exception(error))


async def test_broken_body_is_retryable():
    async with client(lambda _: httpx.Response(200, stream=Broken())) as c:
        with pytest.raises(MountError) as exc:
            await anext(c.iter_pages(DATASET))
    assert exc.value.retryable and exc.value.status_code is None
    assert KEY not in "".join(traceback.format_exception(exc.value))


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("300", "300"),
        ("Tue, 22 Dec 2026 09:00:00 GMT", "Tue, 22 Dec 2026 09:00:00 GMT"),
        (KEY, None),
        ("-1", None),
        ("", None),
        ("Tue, 22 Dec 2026 09:00:00 mock-key", None),
        ("mock-key, 22 Dec 2026 09:00:00 GMT", None),
        ("Tue, 22 Dec 2026 09:00:00 +99999999999999999999", None),
        ("Tue, 99 Dec 2026 09:00:00 GMT", None),
    ],
)
async def test_retry_after(header, expected):
    async with client(lambda _: httpx.Response(429, headers={"Retry-After": header})) as c:
        with pytest.raises(MountError) as exc:
            await anext(c.iter_pages(DATASET))
    assert exc.value.retry_after == expected


async def test_resume_reads_only_the_rest():
    seen = []
    async with server(5, seen=seen, fail={2: 504}) as c:
        pages = await collect(c, page_size=2)
    assert seen == [1, 2, 2, 3]
    assert [r.source_id for p in pages for r in p.records] == ["0", "1", "2", "3", "4"]
    assert [p.received for p in pages] == [2, 4, 5]


@pytest.mark.parametrize(("short", "failed"), [(1, 2), (2, 3), (1, 3)])
async def test_short_page_is_still_found_after_resume(short, failed):
    async with server(5, short=short, fail={failed: 504}) as c:
        with pytest.raises(PageMismatchError):
            await collect(c, page_size=2)


async def test_short_page_without_interruption():
    async with server(5, short=2) as c:
        with pytest.raises(PageMismatchError):
            await collect(c, page_size=2)


async def test_resume_when_the_server_caps_the_page_size():
    async with server(8, cap=3, fail={2: 504}) as c:
        pages = await collect(c, page_size=5)
    assert [r.source_id for p in pages for r in p.records] == [str(i) for i in range(8)]


@pytest.mark.parametrize("last", [RecordPage(3, 5, 5, ()), RecordPage(1, 0, 0, ())])
async def test_finished_dataset_is_not_requested_again(last):
    seen = []
    async with server(5, seen=seen) as c:
        assert [p async for p in c.iter_pages(DATASET, page_size=2, after=last)] == []
    assert seen == []


@pytest.mark.parametrize(
    ("total", "size", "after"),
    [
        (6, 2, RecordPage(1, 5, 2, ())),  # 전체 건수가 바뀜
        (5, 2, RecordPage(1, 5, 4, ())),  # 받은 건수가 전체를 넘김
        (6, 3, RecordPage(1, 6, 2, ())),  # 페이지 크기를 바꿔 이어받음
        (6, 2, RecordPage(1, 6, 3, ())),
    ],
)
async def test_wrong_resume_never_finishes(total, size, after):
    async with server(total) as c:
        with pytest.raises(PageMismatchError) as exc:
            [p async for p in c.iter_pages(DATASET, page_size=size, after=after)]
    assert exc.value.page and not exc.value.retryable


@pytest.mark.parametrize(
    "after",
    [
        RecordPage(0, 5, 0, ()),
        RecordPage(1, 5, 6, ()),
        RecordPage(1, 5, -1, ()),
        RecordPage(True, 5, 2, ()),
        RecordPage(1, "5", 2, ()),
    ],
)
async def test_bad_resume_position(after):
    async with server(5) as c:
        with pytest.raises(ValueError, match="이어받기 위치"):
            await anext(c.iter_pages(DATASET, after=after))


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (httpx.Response(200, json={"header": {"resultCode": "22"}}), "22"),
        (httpx.Response(200, json={"header": {"resultCode": 30}}), "30"),
        (httpx.Response(200, json={"header": {"resultCode": "긴 문장으로 된 오류"}}), None),
        (
            httpx.Response(
                200,
                text="<OpenAPI_ServiceResponse><cmmMsgHeader><errMsg>SERVICE ERROR</errMsg>"
                "<returnReasonCode>22</returnReasonCode></cmmMsgHeader></OpenAPI_ServiceResponse>",
            ),
            "22",
        ),
    ],
)
async def test_body_error_keeps_the_result_code(response, code):
    async with client(lambda _: response) as c:
        with pytest.raises(MountError) as exc:
            await anext(c.iter_records(DATASET))
    error = exc.value
    assert (error.page, error.status_code, error.result_code) == (1, None, code)
    assert not error.retryable and not isinstance(error, PageMismatchError)


@pytest.mark.parametrize(
    ("dataset", "options", "expected"),
    [
        ("15097953", {"place_type": "P1"}, {"srchPlaceTpeCd": "P1"}),
        ("15108066", {"difficulty": "D1"}, {"srchDgdfCd": "D1"}),
        ("15097953", {"trail_name": "대둔산"}, {"srchFrtrlNm": "대둔산"}),
        ("15097953", {"format": "xml", "page_size": 7}, {"type": "xml", "numOfRows": "7"}),
    ],
)
async def test_iter_records_passes_every_option(dataset, options, expected):
    seen = []

    def handler(request):
        seen.append(request.url.params)
        return httpx.Response(200, json={"header": {"resultCode": "03"}})

    async with client(handler) as c:
        assert [r async for r in c.iter_records(dataset, **options)] == []
    assert expected.items() <= dict(seen[0]).items()
