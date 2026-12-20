"""공공데이터포털 데이터 번호별 다운로드 파일 ID와 OpenAPI 경로."""

from types import MappingProxyType

GPX_DATASETS = MappingProxyType(
    {
        "15098177": "FILE_000000002504862",  # 산림청 100대명산
        "15098179": "FILE_000000002501997",  # 오감만족 숲길
        "15098180": "FILE_000000002849061",  # 백두대간 종주길
        "15098181": "FILE_000000002849066",  # 9정맥 종주코스
        "15108080": "FILE_000000007775446",  # 국가숲길 코스
        "15108086": "FILE_000000002645975",  # 전국 주요 봉우리 코스
    }
)

OPEN_APIS = MappingProxyType(
    {
        "15097947": "fmmtnFrtrlPoiInfoService/getFmmtnFrtrlPoiInfoList",
        "15097948": "trnspPoiInfoService/getTrnspPoiInfoList",
        "15097949": "sghtngPoiInfoService/getSghtngPoiInfoList",
        "15097953": "peakPoiInfoService/getPeakPoiInfoList",
        "15097955": "frkrdInfoService/getFrkrdInfoList",
        "15097960": "frtrlRdsfInfoService/getFrtrlRdsfInfoList",
        "15097961": "frtrlEntcRdsfInfoService/getFrtrlEntcRdsfInfoList",
        "15097964": "bkmtnWalrgCrseInfoService/getBkmtnWalrgCrseInfoList",
        "15097966": "poiInfoService/getPoiInfoList",
        "15098010": "fvsnStsfnFrtrlInfoService/getFvsnStsfnFrtrlInfoList",
        "15098013": "bkmtnSmtnrCrseInfoService/getBkmtnSmtnrCrseInfoList",
        "15108060": "ntnFrtrlInfoService/getNtnFrtrlInfoList",
        "15108062": "culturalInfoService/getCulturalInfoList",
        "15108063": "sceneryInfoService/getSceneryInfoList",
        "15108066": "hlthEffctInfoService/getHlthEffctInfoList",
        "15108067": "dangerInfoService/getDangerInfoList",
        "15108069": "wildInfoService1/getWildInfoList1",
    }
)
