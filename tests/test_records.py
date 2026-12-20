import logging
import os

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


@pytest.mark.parametrize("dataset", OPEN_APIS)
async def test_json_catalog(dataset, caplog):
    caplog.set_level(logging.INFO)
    course = dataset in {"15097960", "15097961", "15097964", "15098013", "15108066"}

    def handler(request):
        assert request.url.path == "/B553662/" + OPEN_APIS[dataset]
        params = request.url.params
        assert params["serviceKey"] == "fake+/="
        assert params["srchFrtrlNm"] == "대둔산"
        page = int(params["pageNo"])
        row = {"frtrlId": "010", "frtrlNm": "대둔산", "extra": "원문"}
        row["crseId" if course else "poiId"] = f"00{page}"
        if dataset != "15108066":
            row.update(lat=35.9, lot="127.3")
        if not course:
            row["plcNm" if dataset.startswith("151") else "placeNm"] = "봉우리"
        return httpx.Response(200, json=payload(row if page == 2 else [row], page, 2))

    async with MountClient(
        service_key="fake%2B%2F%3D", transport=httpx.MockTransport(handler)
    ) as c:
        rows = [r async for r in c.iter_records(dataset, page_size=1, trail_name="대둔산")]
    assert [r.source_id for r in rows] == ["001", "002"]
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
        row = await anext(c.iter_records(dataset, page_size=1))
        assert row.source_id and row.raw
