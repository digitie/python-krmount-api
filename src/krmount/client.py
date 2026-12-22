"""한국등산·트레킹지원센터 자료 조회."""

from __future__ import annotations

import asyncio
import json
import os
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass
from types import TracebackType
from typing import Literal, Self
from urllib.parse import quote, unquote

import httpx

from .catalog import GPX_DATASETS, OPEN_APIS
from .gpx import MAX_DOWNLOAD, Track, parse_gpx
from .records import MountError, Record, RecordPage, parse_page

_PORTAL = "https://www.data.go.kr"
_MAX_METADATA = 1024**2


@dataclass(frozen=True, slots=True)
class PortalFile:
    """포털이 지금 내려주는 파일. `file_id`가 달라지면 자료가 새로 등록된 것이다."""

    dataset_id: str
    file_id: str
    name: str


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
            file_id, name = payload["atchFileId"], info["dataNm"]
            valid = (
                payload["status"] is True
                and info["publicDataPk"] == dataset_id
                and str(payload["fileDetailSn"]) == "1"
                and re.fullmatch(r"FILE_[0-9]{15}", file_id) is not None
                and isinstance(name, str)
                and bool(name.strip())
            )
        except (ValueError, KeyError, TypeError, RecursionError):
            valid = False
        if not valid:
            raise ValueError("포털 파일 정보 오류")
        return PortalFile(dataset_id, file_id, name.strip())

    async def download(self, dataset_id: str) -> bytes:
        """현재 파일을 받는다. 조회에 실패하면 옛 파일로 대신하지 않고 예외를 올린다."""
        file = await self.current_file(dataset_id)
        params = {"atchFileId": file.file_id, "fileDetailSn": "1", "insertDataPrcus": "N"}
        data = await self._public("/cmm/cmm/fileDownload.do", params, MAX_DOWNLOAD)
        if not data.startswith(b"PK\x03\x04"):
            raise ValueError("GPX ZIP 다운로드 실패")
        return data

    async def tracks(self, dataset_id: str) -> tuple[Track, ...]:
        return await asyncio.to_thread(parse_gpx, await self.download(dataset_id))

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
                        status=status,
                        retryable=status in (408, 429) or status >= 500,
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
        start_page: int = 1,
        expected_total: int | None = None,
        page_size: int = 100,
        trail_name: str | None = None,
        place_type: str | None = None,
        difficulty: str | None = None,
        format: Literal["json", "xml"] = "json",
    ) -> AsyncIterator[RecordPage]:
        """한 페이지씩 읽는다. 실패한 `MountError.page`부터 다시 시작할 수 있다.

        이어받을 때는 앞서 받은 `RecordPage.total`을 `expected_total`로 준다. 그사이 전체 건수가 바뀌었으면
        실패하므로 서로 다른 시점의 페이지를 섞지 않는다. 필터와 `page_size`는 처음과 같아야 한다.
        """
        path = OPEN_APIS[dataset_id]
        if (
            type(start_page) is not int
            or start_page < 1
            or (start_page > 1 and expected_total is None)
        ):
            raise ValueError("잘못된 시작 페이지 또는 전체 건수 누락")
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

        page = start_page
        # 앞선 페이지는 모두 가득 찼다고 본다. 아니었다면 마지막에 전체 건수가 맞지 않아 실패한다.
        count = (start_page - 1) * page_size
        expected = expected_total
        while True:
            params["pageNo"] = str(page)
            try:
                rows, total = parse_page(await self._request(path, params), page, key=self._key)
                if expected is None:
                    expected = total
                count += len(rows)
                if total != expected or count > total or (not rows and count < total):
                    raise MountError("OpenAPI 전체 건수와 페이지 불일치")
            except MountError as error:
                error.page = page
                raise
            yield RecordPage(page, total, tuple(rows))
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
