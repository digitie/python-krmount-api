import httpx
import pytest

from krmount import MountClient, MountError

DATASET = "15097953"


def server(total, *, fail=None, seen=None, short=None):
    """`fail`은 {페이지: 응답 코드 또는 예외}, `short`는 한 건 적게 주는 페이지."""

    def handler(request):
        page = int(request.url.params["pageNo"])
        size = int(request.url.params["numOfRows"])
        if seen is not None:
            seen.append(page)
        problem = (fail or {}).get(page)
        if isinstance(problem, Exception):
            raise problem
        if problem:
            return httpx.Response(problem)
        ids = range((page - 1) * size, min(page * size, total))
        rows = [{"poiId": i} for i in ids][: size - 1 if page == short else size]
        return httpx.Response(
            200,
            json={
                "header": {"resultCode": "0"},
                "body": {"items": rows, "pageNo": page, "totalCount": total},
            },
        )

    return MountClient(service_key="mock-key", transport=httpx.MockTransport(handler))


@pytest.mark.parametrize(
    ("problem", "status", "retryable"),
    [
        (504, 504, True),
        (500, 500, True),
        (429, 429, True),
        (408, 408, True),
        (403, 403, False),
        (302, 302, False),
        (httpx.ReadTimeout("mock-key"), None, True),
    ],
)
async def test_failure_tells_page_status_and_retryable(problem, status, retryable):
    pages = []
    async with server(5, fail={2: problem}) as c:
        with pytest.raises(MountError) as exc:
            async for page in c.iter_pages(DATASET, page_size=2):
                pages.append(page)
    assert [p.number for p in pages] == [1] and pages[0].total == 5
    error = exc.value
    assert (error.page, error.status, error.retryable) == (2, status, retryable)
    assert "mock-key" not in str(error)


async def test_resume_reads_only_the_rest():
    seen = []
    async with server(5, seen=seen) as c:
        pages = [
            p async for p in c.iter_pages(DATASET, page_size=2, start_page=2, expected_total=5)
        ]
    assert seen == [2, 3]
    assert [r.source_id for p in pages for r in p.records] == ["2", "3", "4"]


async def test_resume_rejects_changed_total():
    async with server(6) as c:
        with pytest.raises(MountError, match="불일치") as exc:
            await anext(c.iter_pages(DATASET, page_size=2, start_page=2, expected_total=5))
    assert exc.value.page == 2 and not exc.value.retryable


async def test_short_page_is_not_a_complete_result():
    async with server(5, short=2) as c:
        with pytest.raises(MountError, match="불일치"):
            [p async for p in c.iter_pages(DATASET, page_size=2)]


@pytest.mark.parametrize("args", [{"start_page": 0}, {"start_page": True}, {"start_page": 2}])
async def test_bad_start(args):
    async with server(5) as c:
        with pytest.raises(ValueError, match="시작 페이지"):
            await anext(c.iter_pages(DATASET, **args))


async def test_body_error_is_not_retryable():
    body = {"header": {"resultCode": "30"}}
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=body))
    async with MountClient(service_key="mock-key", transport=transport) as c:
        with pytest.raises(MountError) as exc:
            await anext(c.iter_records(DATASET))
    assert (exc.value.page, exc.value.status, exc.value.retryable) == (1, None, False)
