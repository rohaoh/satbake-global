"""위성사진 모드 굽기 공통 설정.
좌표: 지역 원점(중심 위경도)에서의 횡메르카토르. 게임 좌표 x = 동쪽(m), z = -북쪽(m)."""
import math, os
# 공항 팩 범위는 Region.half_pack / half_dem (공항이 하나면 ±20.48 km, 여러 곳이면 가장 먼 공항 거리 + 20 km)
# 전 세계 바탕·고도는 지역 팩과 따로 한 번만 굽는다 (bake_global.py): 위경도 격자, 2°×2° 타일, 1/512° 화소(적도에서 약 217 m)
HERE = os.path.dirname(os.path.abspath(__file__))
# 데이터·도구 바이너리는 프로젝트 폴더 밖에 둔다 (폴더 기반 Xcode 프로젝트가 리소스로 복사해 버린다)
HOME = os.environ.get("SATBAKE_HOME", os.path.expanduser("~/Desktop/satbake_data"))
BIN = os.path.join(HOME, "bin")
WORK = os.path.join(HOME, "work"); RAW = os.path.join(WORK, "raw"); OUT = os.path.join(WORK, "out")
for d in (RAW, OUT): os.makedirs(d, exist_ok=True)

class Region:
    def __init__(self, name, lat, lon, reach_m=0.0):
        self.name, self.lat, self.lon = name, lat, lon
        # 팩 반경 = 중심에서 가장 먼 공항까지 거리 + 20 km (접근로가 영상 밖으로 잘리지 않게). 영상 타일 10.24 km, 고도 타일 7.68 km 단위로 올림
        self.reach_m = reach_m
        self.half_pack = math.ceil((reach_m + 20000.0) / 5120.0) * 5120.0
        self.half_dem = math.ceil((self.half_pack + 2560.0) / 3840.0) * 3840.0
        self.proj = f"+proj=tmerc +lat_0={lat} +lon_0={lon} +k=1 +x_0=0 +y_0=0 +datum=WGS84 +units=m +no_defs"
        self.tag = name + "_"                      # 원본 파일 접두사 (지역별로 나뉘어 한 번에 지울 수 있다)
    def bbox(self, half_m):                        # (서, 남, 동, 북) 위경도 근사
        dl = half_m / 111320.0; dn = half_m / (111320.0 * max(0.2, math.cos(math.radians(self.lat))))
        return [self.lon - dn, self.lat - dl, self.lon + dn, self.lat + dl]
    def raw(self, *parts): return os.path.join(RAW, self.tag + "".join(parts))
    def out(self): return os.path.join(OUT, self.name)
    def purge_raw(self):
        for f in os.listdir(RAW):
            if f.startswith(self.tag): os.remove(os.path.join(RAW, f))
RKSS = Region("rkss", 37.5586, 126.7906)
