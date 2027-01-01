#!/usr/bin/env python3
"""지역 원본 목록: 공항 팩 Sentinel-2 L2A (AWS earth-search, TCI+SCL), 고도 Copernicus DEM GLO-30 (AWS), 바탕 Landsat C2 L2 (Planetary Computer)."""
import json, math, sys, time, urllib.request
from common import *
def post(url, body, tries=4):
    for i in range(tries):
        try:
            r = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
            return json.load(urllib.request.urlopen(r, timeout=90))
        except Exception as e:
            if i == tries - 1: raise
            time.sleep(10 * (i + 1))        # 요청 제한 등: 기다렸다 다시
def season_months(rg, level=0):
    """같은 계절 장면만 섞는다 (계절이 다르면 초록/갈색이 타일 경계에서 끊긴다). 북반구 5~6월, 남반구 11~12월이 기본이고,
    장면이 모자라면 level 을 올려 한 달씩 넓힌다. 열대(|위도|<15)는 계절 색 차이가 작아 전체 달을 쓴다."""
    if abs(rg.lat) < 15: return set(range(1, 13))
    lo, hi = (5, 6) if rg.lat > 0 else (11, 12)
    return {((m - 1) % 12) + 1 for m in range(lo - level, hi + level + 1)}
def usable(f):
    """COG 로 읽을 수 있는 장면만: visual·scl 모두 https 의 .tif 여야 한다 (일부 장면은 s3:// 의 JP2 원본을 가리켜 읽히지 않는다)."""
    a = f["assets"]; h = lambda k: a.get(k, {}).get("href", "")
    return all(h(k).startswith("https://") and h(k).split("?")[0].lower().endswith(".tif") for k in ("visual", "scl"))
def s2(rg, n=8):
    """같은 계절·구름 적은 장면을 고른다. 우기 등으로 모자라면 단계적으로 넓힌다:
    구름 기준 10→40→70 %, 기간 2022~2025 → 2019~2025, 계절 ±0~5 개월. 어느 단계든 타일마다 3장이 모이면 멈춘다.
    끝까지 3장이 안 모이면 모인 만큼(타일마다 최소 2장)으로 간다: 2장이면 중앙값이 평균이 되지만 SCL 구름 마스크가 걸러 준다."""
    best = None
    for dt in ("2022-01-01T00:00:00Z/2025-12-31T23:59:59Z", "2019-01-01T00:00:00Z/2025-12-31T23:59:59Z"):
        for lt in (10, 40, 70):
            q = post("https://earth-search.aws.element84.com/v1/search", {"collections": ["sentinel-2-l2a"], "bbox": rg.bbox(rg.half_pack), "datetime": dt,
                     "query": {"eo:cloud_cover": {"lt": lt}}, "limit": 200, "sortby": [{"field": "properties.eo:cloud_cover", "direction": "asc"}]})
            feats_all = [f for f in q["features"] if usable(f)]
            for level in range(0, 6):
                ms = season_months(rg, level); feats = [f for f in feats_all if int(f["properties"]["datetime"][5:7]) in ms]
                tiles = {}
                for f in feats: tiles.setdefault(f["id"].split("_")[1], []).append(f)
                if not tiles: continue
                worst = min(len(v) for v in tiles.values())
                if best is None or worst > best[0]: best = (worst, tiles)
                if worst >= 3: break
            if best and best[0] >= 3: break
        if best and best[0] >= 3: break
    tiles = best[1] if best else {}
    out = []
    for t, fs in tiles.items():         # 타일마다 구름 적은 순으로. 같은 해에 몰리지 않게 연도마다 1장씩 먼저 고르고, 모자라면 남은 장면으로 채운다
        want = max(3, n // max(1, len(tiles))); pick = []; used = set()
        for f in fs:
            y = f["properties"]["datetime"][:4]
            if y not in used: used.add(y); pick.append(f)
            if len(pick) >= want: break
        for f in fs:
            if len(pick) >= want: break
            if f not in pick: pick.append(f)
        for f in pick: out.append((f["id"], f["properties"]["datetime"][:10], f["assets"]["visual"]["href"], f["assets"]["scl"]["href"]))
    return out[:n + 2]
def dem(rg):
    w, s, e, n = rg.bbox(rg.half_dem); urls = []
    for la in range(math.floor(s), math.floor(n) + 1):
        for lo in range(math.floor(w), math.floor(e) + 1):
            a = ("N%02d" if la >= 0 else "S%02d") % abs(la); b = ("E%03d" if lo >= 0 else "W%03d") % abs(lo)
            urls.append(f"https://copernicus-dem-30m.s3.amazonaws.com/Copernicus_DSM_COG_10_{a}_00_{b}_00_DEM/Copernicus_DSM_COG_10_{a}_00_{b}_00_DEM.tif")
    return urls
if __name__ == "__main__":
    rg = RKSS if len(sys.argv) < 4 else Region(sys.argv[1], float(sys.argv[2]), float(sys.argv[3]))
    print("== Sentinel-2"); [print(" ", *x[:2]) for x in s2(rg)]
    print("== DEM"); [print(" ", u.rsplit('/', 1)[1]) for u in dem(rg)]
