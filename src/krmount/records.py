"""공공데이터포털의 JSON/XML 응답과 두 가지 POI 필드 표기를 처리한다."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from urllib.parse import unquote
from xml.etree.ElementTree import Element, ParseError

from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import fromstring


class MountError(Exception):
    """서비스 오류. 인증키가 들어갈 수 있는 URL과 응답 원문은 포함하지 않는다.

    `status`는 HTTP 응답 코드이고 연결 실패와 본문 오류에는 없다. `page`는 실패한 페이지다.
    `retryable`은 연결 실패와 HTTP 408·429·5xx에서만 참이다. 본문 오류는 원인을 구분할 수 없어 거짓이다.
    """

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        page: int | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.page = page
        self.retryable = retryable


@dataclass(frozen=True, slots=True)
class Record:
    source_id: str
    name: str | None
    trail_id: str | None
    trail_name: str | None
    latitude: float | None
    longitude: float | None
    raw: dict[str, object] = field(repr=False)


@dataclass(frozen=True, slots=True)
class RecordPage:
    number: int
    total: int
    records: tuple[Record, ...]


def _text(value: object) -> str | None:
    return str(value).strip() or None if value is not None else None


def _identifier(value: object) -> str | None:
    if value is not None and (isinstance(value, bool) or not isinstance(value, (int, str))):
        raise MountError("잘못된 식별자")
    return _text(value)


def _count(value: object) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        return int(value)
    raise MountError("잘못된 페이지 또는 전체 건수")


def _check_key(value: object, key: str) -> None:
    if isinstance(value, str):
        if key in value or key in unquote(value):
            raise MountError("응답에 인증키 포함")
    elif isinstance(value, dict):
        for field_name, item in value.items():
            _check_key(field_name, key)
            _check_key(item, key)
    elif isinstance(value, list):
        for item in value:
            _check_key(item, key)


def _coordinate(value: object) -> float:
    try:
        return float(_text(value) or "nan")
    except ValueError:
        return float("nan")


def _record(row: dict[str, object]) -> Record:
    poi = _identifier(row.get("poiId"))
    course = _identifier(row.get("crseId"))
    identifier = poi or course
    if not identifier:
        raise MountError("poiId 또는 crseId 누락")
    lat = _coordinate(row.get("lat"))
    lon = _coordinate(row.get("lot"))
    valid = -90 <= lat <= 90 and -180 <= lon <= 180 and lat != 0 and lon != 0
    return Record(
        source_id=identifier,
        name=_text(row.get("placeNm")) or _text(row.get("plcNm")),
        trail_id=_identifier(row.get("frtrlId")),
        trail_name=_text(row.get("frtrlNm")),
        latitude=lat if valid else None,
        longitude=lon if valid else None,
        raw=row,
    )


def _xml(data: bytes) -> dict[str, object]:
    root: Element = fromstring(data, forbid_dtd=True)
    for node in root.iter():
        node.tag = node.tag.rsplit("}", 1)[-1]
    return {
        "header": {"resultCode": root.findtext("header/resultCode")},
        "body": {
            "totalCount": root.findtext("body/totalCount"),
            "pageNo": root.findtext("body/pageNo"),
            "items": [{v.tag: v.text for v in row} for row in root.findall("body/items/item")],
        },
    }


def parse_page(data: bytes, page: int, *, key: str = "") -> tuple[list[Record], int]:
    try:
        if data.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"<"):
            response = _xml(data)
        else:
            payload = json.loads(data)
            response = payload.get("response", payload)
        if key:
            _check_key(response, key)
        header = response.get("header")
        if not isinstance(header, dict):
            raise MountError("OpenAPI 응답 오류")
        code = str(header.get("resultCode")).strip()
        if code == "03":
            return [], 0
        if code not in ("0", "00", "0000"):
            raise MountError("OpenAPI 결과 코드 오류")
        body = response["body"]
        if not isinstance(body, dict) or _count(body["pageNo"]) != page:
            raise MountError("OpenAPI 페이지 불일치")
        total = _count(body["totalCount"])
        rows = body.get("items") or []
        if isinstance(rows, dict):
            rows = rows["item"] or []
        if isinstance(rows, dict):
            rows = [rows]
        if total < 0 or not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            raise MountError("OpenAPI 목록 형식 오류")
        return [_record(row) for row in rows], total
    except (
        RecursionError,
        ValueError,
        AttributeError,
        KeyError,
        TypeError,
        ParseError,
        DefusedXmlException,
    ):
        raise MountError("OpenAPI 응답 파싱 실패") from None
