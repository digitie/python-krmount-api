import json
import logging
import os
from pathlib import Path

import httpx
import pytest

from krmount import OPEN_APIS, MountClient, MountError


def payload(row, page=1, total=1):
    return {
        "response": {
            "header": {"resultCode": "0"},
            "body": {"items": {"item": row}, "pageNo": page, "totalCount": total},
        }
    }


PORTAL = json.loads(Path(__file__).with_name("portal_rows.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("dataset", PORTAL)
async def test_json_catalog(dataset, caplog):
    caplog.set_level(logging.INFO)
    assert PORTAL.keys() == OPEN_APIS.keys()
    fixture = PORTAL[dataset]
    course = "crseId" in fixture["row"]

    def handler(request):
        assert request.url.path == "/B553662/" + fixture["path"]
        params = request.url.params
        assert params["serviceKey"] == "fake+/="
        assert params["srchFrtrlNm"] == "대둔산"
        page = int(params["pageNo"])
        row = dict(fixture["row"], extra="원문")
        if not course:
            row["poiId"] = f"00{page}"
        return httpx.Response(200, json=payload(row if page == 2 else [row], page, 2))

    async with MountClient(
        service_key="fake%2B%2F%3D", transport=httpx.MockTransport(handler)
    ) as c:
        rows = [r async for r in c.iter_records(dataset, page_size=1, trail_name="대둔산")]
    assert [r.source_id for r in rows] == ["001", "001" if course else "002"]
    assert rows[0].name == (None if course else "봉우리")
    assert rows[0].longitude == (None if dataset == "15108066" else 127.3)
    assert rows[0].raw["extra"] == "원문" and rows[0].trail_id == "010"
    assert "fake" not in caplog.text


async def test_xml():
    xml = b"""<response><header><resultCode>00</resultCode></header>
      <body><items><item><poiId>001</poiId><lat>123</lat><lot>127</lot></item></items>
      <pageNo>1</pageNo><totalCount>1</totalCount></body></response>"""
    async with MountClient(
        service_key="mock-key",
        transport=httpx.MockTransport(lambda req: httpx.Response(200, content=xml)),
    ) as c:
        (row,) = [r async for r in c.iter_records("15097953", format="xml")]
        assert row.source_id == "001" and row.latitude is row.longitude is None


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(403),
        httpx.Response(200, json={"header": {"resultCode": "30", "resultMsg": "mock-key"}}),
        httpx.Response(
            200,
            text="<OpenAPI_ServiceResponse><returnReasonCode>30</returnReasonCode></OpenAPI_ServiceResponse>",
        ),
        httpx.Response(200, json=payload({"poiId": "1", "echo": "mock-key"})),
        httpx.Response(200, json=payload({"renamed": "1"})),
        httpx.Response(200, json=payload([])),
        httpx.Response(200, json=payload({"poiId": "1"}, page=2)),
    ],
)
async def test_rejects_http_and_body_errors(response):
    async with MountClient(
        service_key="mock-key", transport=httpx.MockTransport(lambda r: response)
    ) as c:
        with pytest.raises(MountError) as exc:
            await anext(c.iter_records("15108060"))
    assert "mock-key" not in str(exc.value)


async def test_no_key(monkeypatch):
    monkeypatch.delenv("DATA_GO_KR_SERVICE_KEY", raising=False)
    async with MountClient() as c:
        with pytest.raises(MountError, match="DATA_GO_KR_SERVICE_KEY"):
            await anext(c.iter_records("15097953"))


@pytest.mark.live
@pytest.mark.skipif(not os.getenv("DATA_GO_KR_SERVICE_KEY"), reason="서비스 키 없음")
@pytest.mark.parametrize("dataset", OPEN_APIS)
async def test_live_records(dataset):
    async with MountClient() as c:
        records = c.iter_records(dataset, page_size=1)
        first = await anext(records)
        assert first.source_id and first.raw
        second = await anext(records, None)
        if second is not None:
            assert second.source_id and second.raw


@pytest.mark.parametrize("field", ["poiId", "crseId", "frtrlId", "pageNo", "totalCount"])
@pytest.mark.parametrize("bad", [False, True, {}, [], 1.8])
async def test_reject_non_scalar_ids_and_counts(field, bad):
    body = payload({"poiId": "001"})
    target = body["response"]["body"]
    if field not in target:
        target = target["items"]["item"]
    target[field] = bad
    async with MountClient(
        service_key="mock-key",
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=body)),
    ) as c:
        with pytest.raises(MountError):
            await anext(c.iter_records("15097953"))


@pytest.mark.parametrize(
    "extra",
    [
        rb'"placeNm":"fake\u002bkey"',
        rb'"nested":[{"fake\u002bkey":0}]',
        rb'"nested":[{"value":"fake\u00252Bkey"}]',
        b"<placeNm>fake&#43;key</placeNm>",
    ],
)
async def test_decoded_secret(extra):
    if extra.startswith(b"<"):
        content = (
            b"<response><header><resultCode>0</resultCode></header><body>"
            b"<pageNo>1</pageNo><totalCount>1</totalCount><items><item><poiId>1</poiId>"
            + extra
            + b"</item></items></body></response>"
        )
    else:
        content = (
            b'{"header":{"resultCode":"0"},"body":{"pageNo":1,"totalCount":1,'
            b'"items":[{"poiId":1,' + extra + b"}]}}"
        )
    async with MountClient(
        service_key="fake+key",
        transport=httpx.MockTransport(lambda _: httpx.Response(200, content=content)),
    ) as c:
        with pytest.raises(MountError, match="인증키") as exc:
            await anext(c.iter_records("15097953"))
    assert "fake" not in str(exc.value)


async def test_coordinate_error_keeps_sibling_and_repeated_course():
    rows = [{"crseId": 7, "lat": lat, "lot": 127} for lat in ("unknown", "37")]
    async with MountClient(
        service_key="mock-key",
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload(rows, "1", "2"))),
    ) as c:
        bad, good = [r async for r in c.iter_records("15097960")]
    assert bad.source_id == good.source_id == "7"
    assert bad.latitude is bad.longitude is None and bad.raw["lat"] == "unknown"
    assert (good.latitude, good.longitude) == (37, 127)
