"""한국등산·트레킹지원센터 자료 조회."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from types import TracebackType
from typing import Literal, Self
from urllib.parse import quote, unquote

import httpx

from .catalog import GPX_DATASETS, OPEN_APIS
from .gpx import MAX_DOWNLOAD, Track, parse_gpx
from .records import MountError, Record, parse_page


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

    async def download(self, dataset_id: str) -> bytes:
        params = {
            "atchFileId": GPX_DATASETS[dataset_id],
            "fileDetailSn": "1",
            "insertDataPrcus": "N",
        }
        async with self._http.stream(
            "GET", "https://www.data.go.kr/cmm/cmm/fileDownload.do", params=params
        ) as response:
            response.raise_for_status()
            data = bytearray()
            async for chunk in response.aiter_bytes():
                if len(data) + len(chunk) > MAX_DOWNLOAD:
                    raise ValueError("다운로드 크기 초과")
                data.extend(chunk)
        if not data.startswith(b"PK\x03\x04"):
            raise ValueError("GPX ZIP 다운로드 실패")
        return bytes(data)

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
                    raise MountError(f"OpenAPI HTTP {response.status_code}")
                content = bytearray()
                async for chunk in response.aiter_bytes():
                    content.extend(chunk)
                    if len(content) > 8 * 1024**2:
                        raise MountError("OpenAPI 응답 크기 초과")
            finally:
                await response.aclose()
        except httpx.HTTPError:
            raise MountError("OpenAPI 연결 실패") from None
        for token in {self._key, quote(self._key, safe="")}:
            if token.encode() in content:
                raise MountError("응답에 인증키 포함")
        return bytes(content)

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
        path = OPEN_APIS[dataset_id]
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

        page = 1
        count = 0
        expected = None
        while True:
            params["pageNo"] = str(page)
            rows, total = parse_page(await self._request(path, params), page, key=self._key)
            if expected is None:
                expected = total
            if total != expected or count + len(rows) > total or (not rows and count < total):
                raise MountError("OpenAPI 전체 건수와 페이지 불일치")
            for row in rows:
                yield row
            count += len(rows)
            if count == total:
                break
            page += 1
