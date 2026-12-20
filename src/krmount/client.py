"""한국등산·트레킹지원센터 자료 조회."""

from __future__ import annotations

import asyncio
from types import TracebackType

import httpx

from .catalog import GPX_DATASETS
from .gpx import MAX_DOWNLOAD, Track, parse_gpx


class MountClient:
    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._http = httpx.AsyncClient(timeout=60, transport=transport)

    async def __aenter__(self) -> MountClient:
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
