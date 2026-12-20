# python-krmount-api

[한국등산·트레킹지원센터 공개 자료](https://komount.or.kr/html/index.do?html=public_data2)를 읽는 비공식 Python 3.11+ 비동기 라이브러리다. GPX ZIP 6종은 인증 없이 받을 수 있다. OpenAPI 17종은 공공데이터포털에서 해당 서비스의 활용 승인을 받은 키가 필요하다.

## 설치와 조회

저장소에서 `python -m pip install .`을 실행한다.

```python
import asyncio
from krmount import MountClient

async def main():
    async with MountClient() as client:
        tracks = await client.tracks("15098177")
        for track in tracks:
            print(track.mountain_name, track.source_id, track.name)
            for segment in track.segments:
                coordinates = [(p.lon, p.lat) for p in segment]
                print(len(coordinates))

asyncio.run(main())
```

`download(dataset_id)`는 원본 ZIP 바이트를 반환한다. `parse_gpx(data)`는 단일 GPX 또는 ZIP을 읽어 트랙 튜플을 반환한다. 전국 주요 봉우리처럼 큰 자료는 동기 반복자 `iter_gpx(data)`를 별도 작업 스레드에서 소비하면 한 번에 보유하는 트랙 수를 줄일 수 있다. ZIP은 64 MiB, 개별 GPX는 24 MiB, GPX 합계는 640 MiB와 10,000개까지 허용한다. 파일을 디스크에 풀지 않는다.

`Track.member`는 원본 파일 경로, `source_id`는 경로와 문서 내 트랙 순번을 합친 값이다. 다른 자료와 구분할 때는 데이터 번호를 함께 사용한다. 이름이 비었으면 파일명에서 확장자를 뺀다. 점은 WGS84 경도·위도와 선택 고도(`ele`)를 보존한다. 트랙이 없는 문서에서는 경로를 읽는다. 구간 사이를 선으로 잇지 않는다. 웨이포인트는 경로에 넣지 않는다.

## OpenAPI

`DATA_GO_KR_SERVICE_KEY`를 설정하거나 `MountClient(service_key=...)`로 주입한다. 비동기 함수에서 다음과 같이 호출한다.

```python
async with MountClient() as client:
    async for row in client.iter_records("15097953", trail_name="대둔산", page_size=100):
        print(row.trail_id, row.trail_name, row.name, row.latitude, row.longitude)
```

- `format="json"`이 기본이고 `"xml"`도 지원한다. `place_type`은 장소유형 검색을 제공하는 API에만, `difficulty`는 건강효과 자료에만 쓴다.
- `Record.source_id`는 `poiId` 또는 `crseId`다. 노면·코스 자료에는 같은 코스의 여러 지점이 있을 수 있다. `raw`에 원본 필드를 보존한다. 건강효과 자료는 좌표가 없다.
- 서비스 오류, 응답 형식 오류, 조회 도중 전체 건수가 바뀐 경우 `MountError`가 발생한다. 처리 도중 실패한 목록을 완전한 자료로 사용하지 않는다.

[데이터 번호와 검증 기록](docs/map-1691.md)을 참고한다. 개발용 설치는 `python -m pip install -e '.[dev]'`, 기본 검사는 `pytest`, 실조회는 `pytest -m live`로 실행한다.
