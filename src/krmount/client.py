"""한국등산·트레킹지원센터 자료 조회."""

from __future__ import annotations

import asyncio
import json
import os
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from types import TracebackType
from typing import Literal, Self
from urllib.parse import quote, unquote

import httpx

from .catalog import GPX_DATASETS, OPEN_APIS
from .gpx import MAX_DOWNLOAD, Track, parse_gpx
from .records import MountError, PageMismatchError, Record, RecordPage, parse_page

_PORTAL = "https://www.data.go.kr"
_MAX_METADATA = 1024**2
_FILE_ID = re.compile(r"FILE_[0-9]{15}")
# kor-travel-common의 `TRANSIENT_HTTP_STATUSES`와 같다.
_TRANSIENT_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504})
# 표준 HTTP 날짜만 받는다. `parsedate_to_datetime`은 날짜 앞뒤의 다른 글자도 받아들인다.
_HTTP_DATE = re.compile(
    r"[A-Z][a-z]{2}, [0-9]{2} [A-Z][a-z]{2} [0-9]{4} [0-9]{2}:[0-9]{2}:[0-9]{2} GMT"
)


def _retry_after(value: str | None) -> str | None:
    text = (value or "").strip()
    if text.isascii() and text.isdecimal() and len(text) <= 10:
        return text
    if _HTTP_DATE.fullmatch(text) is None:
        return None
    try:
        parsedate_to_datetime(text)
    except ValueError:
        return None
    return text


@dataclass(frozen=True, slots=True)
class PortalFile:
    """포털이 지금 내려주는 파일. `file_id`가 달라지면 자료가 새로 등록된 것이다.

    `title`은 포털의 자료 제목이다. 내려받는 파일의 이름이 아니다.
    """

    dataset_id: str
    file_id: str
    title: str


class MountClient:
    def __init__(
        self, *, service_key: str | None = None, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._key = unquote((service_key or os.getenv("DATA_GO_KR_SERVICE_KEY", "")).strip())
        self._transport = transport or httpx.AsyncHTTPTransport()
        self._http = httpx.AsyncClient(timeout=60, transport=self._transport)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self, typ: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _public(self, path: str, params: dict[str, str], limit: int) -> bytes:
        async with self._http.stream("GET", _PORTAL + path, params=params) as response:
            response.raise_for_status()
            data = bytearray()
            async for chunk in response.aiter_bytes():
                if len(data) + len(chunk) > limit:
                    raise ValueError("다운로드 크기 초과")
                data.extend(chunk)
        return bytes(data)

    async def current_file(self, dataset_id: str) -> PortalFile:
        """데이터 번호만으로 현재 파일을 조회한다. 공급자가 자료를 다시 올리면 파일 ID가 바뀐다."""
        if dataset_id not in GPX_DATASETS:
            raise KeyError(dataset_id)
        params = {
            "publicDataPk": dataset_id,
            "publicDataDetailPk": "",
            "atchFileId": "",
            "fileDetailSn": "1",
            "publicDataTyCode": "PR0051",
        }
        data = await self._public("/tcs/dss/selectFileDataDownload.do", params, _MAX_METADATA)
        try:
            payload = json.loads(data)
            info = payload["dataSetFileDetailInfo"]
            file_id, title = payload["atchFileId"], info["dataNm"]
            valid = (
                payload["status"] is True
                and info["publicDataPk"] == dataset_id
                and str(payload["fileDetailSn"]) == "1"
                and _FILE_ID.fullmatch(file_id) is not None
                and isinstance(title, str)
                and bool(title.strip())
            )
        except (ValueError, KeyError, TypeError, RecursionError):
            valid = False
        if not valid:
            raise ValueError("포털 파일 정보 오류")
        return PortalFile(dataset_id, file_id, title.strip())

    async def download(self, dataset_id: str, *, file: PortalFile | None = None) -> bytes:
        """현재 파일을 받는다. 조회에 실패하면 옛 파일로 대신하지 않고 예외를 올린다.

        파일 ID를 함께 기록하려면 `current_file()`의 결과를 `file`로 준다. 다시 조회하지 않고 그 파일을
        받으므로 기록한 ID와 내용이 어긋나지 않는다.
        """
        if file is None:
            file = await self.current_file(dataset_id)
        elif file.dataset_id != dataset_id or _FILE_ID.fullmatch(file.file_id) is None:
            raise ValueError("다른 자료의 파일이거나 잘못된 파일 ID")
        params = {"atchFileId": file.file_id, "fileDetailSn": "1", "insertDataPrcus": "N"}
        data = await self._public("/cmm/cmm/fileDownload.do", params, MAX_DOWNLOAD)
        if not data.startswith(b"PK\x03\x04"):
            raise ValueError("GPX ZIP 다운로드 실패")
        return data

    async def tracks(self, dataset_id: str, *, file: PortalFile | None = None) -> tuple[Track, ...]:
        return await asyncio.to_thread(parse_gpx, await self.download(dataset_id, file=file))

    async def _request(self, path: str, params: dict[str, str]) -> bytes:
        if not self._key:
            raise MountError("DATA_GO_KR_SERVICE_KEY 필요")
        # 키가 든 URL을 httpx의 INFO 요청 로그에 보내지 않는다.
        request = self._http.build_request(
            "GET",
            f"https://apis.data.go.kr/B553662/{path}",
            params={**params, "serviceKey": self._key},
        )
        try:
            response = await self._transport.handle_async_request(request)
            try:
                if response.status_code != 200:
                    status = response.status_code
                    raise MountError(
                        f"OpenAPI HTTP {status}",
                        status_code=status,
                        retry_after=_retry_after(response.headers.get("retry-after")),
                        retryable=status in _TRANSIENT_STATUSES,
                    )
                content = bytearray()
                async for chunk in response.aiter_bytes():
                    content.extend(chunk)
                    if len(content) > 8 * 1024**2:
                        raise MountError("OpenAPI 응답 크기 초과")
            finally:
                await response.aclose()
        except httpx.HTTPError:
            raise MountError("OpenAPI 연결 실패", retryable=True) from None
        for token in {self._key, quote(self._key, safe="")}:
            if token.encode() in content:
                raise MountError("응답에 인증키 포함")
        return bytes(content)

    async def iter_pages(
        self,
        dataset_id: str,
        *,
        after: RecordPage | None = None,
        page_size: int = 100,
        trail_name: str | None = None,
        place_type: str | None = None,
        difficulty: str | None = None,
        format: Literal["json", "xml"] = "json",
    ) -> AsyncIterator[RecordPage]:
        """한 페이지씩 읽는다. `after`에 마지막으로 받은 페이지를 주면 그다음부터 이어받는다.

        저장본에서 이어받을 때는 `RecordPage(number, total, received, records=())`를 만들어 준다. 이미 다
        받았으면 요청하지 않고 끝난다. 필터와 `page_size`는 처음과 같아야 한다. 전체 건수가 바뀌었거나
        실제로 받은 건수가 끝내 맞지 않으면 `PageMismatchError`가 난다.
        """
        path = OPEN_APIS[dataset_id]
        if after is not None and (
            any(type(n) is not int for n in (after.number, after.total, after.received))
            or after.number < 1
            or not 0 <= after.received <= after.total
        ):
            raise ValueError("잘못된 이어받기 위치")
        if (
            type(page_size) is not int
            or not 1 <= page_size <= 9999
            or format not in ("json", "xml")
        ):
            raise ValueError("잘못된 페이지 크기 또는 형식")
        params = {"numOfRows": str(page_size), "type": format}
        if trail_name:
            params["srchFrtrlNm"] = trail_name
        if place_type:
            if dataset_id not in {
                "15097947",
                "15097948",
                "15097949",
                "15097953",
                "15097955",
                "15097966",
                "15098010",
                "15108060",
                "15108063",
                "15108067",
            }:
                raise ValueError("장소유형 필터 미지원")
            params["srchPlaceTpeCd"] = place_type
        if difficulty:
            if dataset_id != "15108066":
                raise ValueError("난이도 필터 미지원")
            params["srchDgdfCd"] = difficulty

        if after is not None and after.received == after.total:
            return
        page = after.number + 1 if after else 1
        count = after.received if after else 0
        expected = after.total if after else None
        while True:
            params["pageNo"] = str(page)
            try:
                rows, total = parse_page(await self._request(path, params), page, key=self._key)
                if expected is None:
                    expected = total
                count += len(rows)
                if total != expected or count > total or (not rows and count < total):
                    raise PageMismatchError("OpenAPI 전체 건수와 페이지 불일치")
            except MountError as error:
                error.page = page
                raise
            yield RecordPage(page, total, count, tuple(rows))
            if count == total:
                break
            page += 1

    async def iter_records(
        self,
        dataset_id: str,
        *,
        page_size: int = 100,
        trail_name: str | None = None,
        place_type: str | None = None,
        difficulty: str | None = None,
        format: Literal["json", "xml"] = "json",
    ) -> AsyncIterator[Record]:
        """한 데이터셋을 페이지 순서대로 읽는다. 노면·건강효과의 crseId는 반복될 수 있다."""
        async for page in self.iter_pages(
            dataset_id,
            page_size=page_size,
            trail_name=trail_name,
            place_type=place_type,
            difficulty=difficulty,
            format=format,
        ):
            for record in page.records:
                yield record
