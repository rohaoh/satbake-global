#!/usr/bin/env python3
"""전 세계 바탕 영상(Landsat, 같은 계절 합성)과 전 세계 고도(Copernicus DEM)를 지역 팩과 따로 한 번만 굽는다.
격자: 위경도(EPSG:4326), 2°×2° 타일, 1/512° 화소(적도에서 약 217 m, 고위도 동서 방향은 더 촘촘), 타일 1024 화소 + 고도는 가장자리 한 줄 겹침(1025).
결과: work/out/_global/base240/<lat>_<lon>.ktx2, dem240/<lat>_<lon>.f16z (바이트 분리 + Zstd), manifest.json (타일 목록). 땅이 있는 타일만(Copernicus DEM 타일 목록 기준).
진행 기록 ~/Desktop/satbake_data/progress_global.json, 다시 시작하면 끝난 타일은 건너뜀. 사용: bake_global.py [위도 경도 ...] (지정 없으면 전부)"""
import glob, json, os, sys, time, traceback, urllib.request
import numpy as np
from osgeo import gdal
from common import *
import bake, fetch, fetch_list
gdal.UseExceptions(); gdal.PushErrorHandler('CPLQuietErrorHandler')
G_OUT = os.path.join(OUT, "_global"); PROG = os.path.join(HOME, "progress_global.json")
PX = 1024; DEG = 2; RES = 1 / 512.0
def land_tiles():
    p = os.path.join(WORK, "tileList.txt")
    if not os.path.exists(p): open(p, "wb").write(urllib.request.urlopen("https://copernicus-dem-30m.s3.amazonaws.com/tileList.txt", timeout=120).read())
    have = set()
    for l in open(p).read().split():
        try: a = l.split("_"); la = int(a[4][1:]) * (1 if a[4][0] == "N" else -1); lo = int(a[6][1:]) * (1 if a[6][0] == "E" else -1); have.add((la, lo))
        except Exception: pass
    tiles = set()
    for la, lo in have: tiles.add((la // DEG * DEG, lo // DEG * DEG))
    pri = set()      # 공항 팩이 있는 타일을 먼저 (지역 목록 순서대로: 한국 먼저)
    rp = os.path.join(WORK, "regions.json")
    order = []
    if os.path.exists(rp):
        for r in json.load(open(rp)):
            t = (int(r["lat"] // DEG * DEG), int(r["lon"] // DEG * DEG))
            if t in tiles and t not in pri: pri.add(t); order.append(t)
    return order + sorted(tiles - pri)
class GRegion(Region):       # 전역 타일 한 장 = 임시 지역 (원본 파일 접두사용)
    def __init__(self, la, lo): super().__init__(f"g{la}_{lo}", la + DEG / 2, lo + DEG / 2)
def warp_geo(dst, srcs, la, lo, dtype, resample, nodata, extra=0):
    if os.path.exists(dst): return
    n = PX + extra; w = lo; e = lo + n * RES; so = la; no = la + n * RES
    opts = gdal.WarpOptions(format="GTiff", dstSRS="EPSG:4326", outputBounds=(w, so, e, no), width=n, height=n, resampleAlg=resample, outputType=dtype, dstNodata=nodata,
                            creationOptions=["COMPRESS=DEFLATE", "TILED=YES"], multithread=True, warpMemoryLimit=512)
    for i in range(4):
        try: gdal.Warp(dst + ".part", srcs, options=opts); os.replace(dst + ".part", dst); return
        except Exception:
            if os.path.exists(dst + ".part"): os.remove(dst + ".part")
            if i == 3: raise
            time.sleep(20 * (i + 1))
def do_tile(la, lo):
    rg = GRegion(la, lo); t0 = time.time(); t_fetch = 0.0; os.makedirs(os.path.join(G_OUT, "base240"), exist_ok=True); os.makedirs(os.path.join(G_OUT, "dem240"), exist_ok=True)
    # 고도: DEM 1° 타일 4장을 1025² 로 (서쪽·남쪽 기준 격자: 북쪽이 위)
    urls = []
    for a in range(la, la + DEG + 1):
        for b in range(lo, lo + DEG + 1):
            urls.append(f"https://copernicus-dem-30m.s3.amazonaws.com/Copernicus_DSM_COG_10_{('N%02d' if a >= 0 else 'S%02d') % abs(a)}_00_{('E%03d' if b >= 0 else 'W%03d') % abs(b)}_00_DEM/Copernicus_DSM_COG_10_{('N%02d' if a >= 0 else 'S%02d') % abs(a)}_00_{('E%03d' if b >= 0 else 'W%03d') % abs(b)}_00_DEM.tif")
    ok = []
    for u in urls:
        try: gdal.Open("/vsicurl/" + u); ok.append("/vsicurl/" + u)
        except Exception: pass
    tf = time.time(); dem_tif = rg.raw("dem.tif"); warp_geo(dem_tif, ok, la, lo, gdal.GDT_Float32, "average", -9999, extra=1)
    t_fetch += time.time() - tf
    d = gdal.Open(dem_tif).ReadAsArray(); d = np.where(d < -1000, 0, d).astype("<f2")
    dfile = os.path.join(G_OUT, "dem240", f"{la}_{lo}.f16z"); bake.write_f16z(dfile, d)
    # 바탕: Landsat 같은 계절 합성 (타일 범위를 임시 지역처럼 검색)
    w, s, e, n = lo, la, lo + DEG, la + DEG; tok = json.load(urllib.request.urlopen("https://planetarycomputer.microsoft.com/api/sas/v1/token/landsat-c2-l2", timeout=30))["token"]
    q = fetch_list.post("https://planetarycomputer.microsoft.com/api/stac/v1/search", {"collections": ["landsat-c2-l2"], "bbox": [w, s, e, n], "datetime": "2022-01-01/2025-12-31",
                        "query": {"eo:cloud_cover": {"lt": 40}, "platform": {"in": ["landsat-8", "landsat-9"]}}, "limit": 500, "sortby": [{"field": "properties.eo:cloud_cover", "direction": "asc"}]})
    feats = q["features"]
    def overlap(f):    # 장면 상자가 타일을 덮는 비율. 가장자리만 스치는 장면(5% 미만)은 받지 않는다
        bb = f["bbox"]; ww = max(0, min(bb[2], e) - max(bb[0], w)); hh = max(0, min(bb[3], n) - max(bb[1], s)); return ww * hh / ((e - w) * (n - s))
    byprow = {}
    for f in feats:
        if overlap(f) >= 0.05: byprow.setdefault((f["properties"]["landsat:wrs_path"], f["properties"]["landsat:wrs_row"]), []).append(f)
    # 같은 계절을 우선하되, 경로/행마다 따로 넓힌다: 전체에서 한 번만 넓히면 그 계절에 장면이 없는 경로/행이 통째로 비어 단색 구멍이 된다
    groups = {}
    for pr, fs in byprow.items():
        for level in range(0, 7):
            ms = fetch_list.season_months(rg, level); sel = [f for f in fs if int(f["properties"]["datetime"][5:7]) in ms]
            if len(sel) >= 4: break
        if not sel: sel = fs
        groups[pr] = sel
    PER_PATHROW = 5          # 경로/행마다 4~6장(구름 적은 순): 2장이면 중앙값이 평균이 되어 구름이 남는다
    chosen = [f for pr, fs in sorted(groups.items()) for f in fs[:PER_PATHROW]]
    tf = time.time(); failed_scenes = set()
    def fetch_scene(f):
        """장면 하나(QA + 밴드 3개)를 받는다. 이 장면이 안 열리면(일부 장면은 Azure 가 403 을 준다) 그 장면만 버리고 타일은 계속한다."""
        try:
            warp_geo(rg.raw(f"ls_{f['id']}_qa.tif"), "/vsicurl/" + f["assets"]["qa_pixel"]["href"] + "?" + tok, la, lo, gdal.GDT_UInt16, "near", 1)
            for b in ("red", "green", "blue"): warp_geo(rg.raw(f"ls_{f['id']}_{b}.tif"), "/vsicurl/" + f["assets"][b]["href"] + "?" + tok, la, lo, gdal.GDT_UInt16, "average", 0)
            return True
        except Exception as e:
            for x in glob.glob(rg.raw(f"ls_{f['id']}_*")): os.remove(x)
            return False
    import concurrent.futures as cf
    with cf.ThreadPoolExecutor(int(os.environ.get("SAT_GTHREADS", "8"))) as ex:       # 원격 읽기 대기가 대부분이라 스레드로 겹친다
        okflags = list(ex.map(fetch_scene, chosen))
    chosen = [f for f, ok in zip(chosen, okflags) if ok]
    if len(chosen) < 2 and len(okflags) >= 2: raise RuntimeError(f"쓸 수 있는 장면 {len(chosen)}장 (받은 시도 {len(okflags)}장)")
    t_fetch += time.time() - tf          # 받기 = 장면 검색 제외, 원격 읽기(워프) 시간
    def stack(mask):       # mask: QA 비트(0 채움, 1 확장 구름, 2 권운, 3 구름, 4 구름 그림자, 5 눈) 중 가릴 것
        out = []
        for f in chosen:
            qa = gdal.Open(rg.raw(f"ls_{f['id']}_qa.tif")).ReadAsArray(); bad = (qa & mask) != 0
            ch = []
            for b in ("red", "green", "blue"):
                dn = gdal.Open(rg.raw(f"ls_{f['id']}_{b}.tif")).ReadAsArray().astype(np.float32); ch.append(np.where((dn > 0) & ~bad, np.clip(dn * 0.0000275 - 0.2, 0, 1), np.nan))
            out.append(np.stack(ch))
        return out
    acc = stack(0b111111)
    # 장면이 없거나(극지방: Landsat 은 위도 약 ±82.7° 너머를 찍지 않는다) 마스크로 비어 버린 화소는 단계적으로 채운다:
    # 1) 눈 마스크 때문에 빈 곳(히말라야·알프스·극지 빙하처럼 1년 내내 눈인 곳)은 눈 마스크 없이 다시 합성해 실제 눈 색을 쓴다
    # 2) 그래도 빈 곳은 고도로: 바다(≤ 5 m)는 물 색, 땅은 고위도(|위도| ≥ 60°)면 얼음색, 아니면 마른 땅 색
    land = d[:PX, :PX].astype(np.float32) > 5
    fb = np.zeros((3, PX, PX), np.uint8); fb[:] = np.array([28, 52, 70], np.uint8)[:, None, None]
    fb[:, land] = np.array([228, 234, 240] if abs(la) >= 60 or abs(la + DEG) >= 60 else [118, 108, 88], np.uint8)[:, None]
    def to_rgb(rho): return (np.clip(np.nan_to_num(rho, nan=0.0) / 0.30, 0, 1) ** (1 / 1.7) * 255).astype(np.uint8)
    if not acc: img = fb
    else:
        rho = bake.fast_median(np.stack(acc)); hole = np.isnan(rho).any(axis=0); img = to_rgb(rho)
        if hole.mean() > 0.0005:
            rho2 = bake.fast_median(np.stack(stack(0b011111))); hole2 = np.isnan(rho2).any(axis=0); img2 = to_rgb(rho2)
            img[:, hole & ~hole2] = img2[:, hole & ~hole2]; hole = hole & hole2
        img[:, hole] = fb[:, hole]
    sea = ~land; img[:, sea] = np.maximum(img[:, sea], np.array([12, 30, 48], np.uint8)[:, None])     # 수면은 반사율이 0 에 가까워 새까맣게 나온다: 어두운 청색 하한을 둔다
    png = rg.raw("base.png"); bake.write_png(png, np.ascontiguousarray(img.transpose(1, 2, 0)))
    kfile = os.path.join(G_OUT, "base240", f"{la}_{lo}.ktx2"); bake.to_ktx2(png, kfile)
    tot = time.time() - t0; return {"dem": os.path.relpath(dfile, OUT), "base": os.path.relpath(kfile, OUT), "bytes": os.path.getsize(kfile), "scenes": len(acc), "sec": round(tot), "fetch_sec": round(t_fetch), "bake_sec": round(tot - t_fetch)}, rg
def verify(rec):
    k = os.path.join(OUT, rec["base"]); d = os.path.join(OUT, rec["dem"])
    if not os.path.exists(k) or not os.path.exists(d): return False
    import subprocess
    from zcompat import zstd
    if len(zstd.decompress(open(d, "rb").read())) != (PX + 1) ** 2 * 2 or not (500 < os.path.getsize(k) < 6_000_000): return False
    return subprocess.run([bake.KTX, "validate", k], capture_output=True, env=bake.ENV, close_fds=False).returncode == 0
def work(t):
    la, lo = t; rec, rg = do_tile(la, lo)
    if not verify(rec): raise RuntimeError("검증 실패")
    rg.purge_raw(); return rec
def main():
    import concurrent.futures as cf
    p = json.load(open(PROG)) if os.path.exists(PROG) else {"done": {}, "failed": {}, "skipped": {}}; p.setdefault("skipped", {})
    todo = land_tiles() if len(sys.argv) < 3 else [(int(sys.argv[1]), int(sys.argv[2]))]
    queue = [t for t in todo if f"{t[0]}_{t[1]}" not in p["done"] and f"{t[0]}_{t[1]}" not in p["skipped"]]
    workers = int(os.environ.get("SAT_WORKERS", "3")); active = {}
    with cf.ProcessPoolExecutor(workers) as pool:
        while queue or active:
            while queue and len(active) < workers: t = queue.pop(0); active[pool.submit(work, t)] = t
            done, _ = cf.wait(active, return_when=cf.FIRST_COMPLETED)
            for fu in done:
                t = active.pop(fu); key = f"{t[0]}_{t[1]}"
                try: p["done"][key] = fu.result(); p["failed"].pop(key, None); print("완료", key, p["done"][key], flush=True)
                except Exception as e:
                    f = p["failed"].setdefault(key, {"count": 0}); f["count"] += 1; f["error"] = str(e)[:200]; print("실패", key, f, flush=True)
                    if f["count"] >= 3: p["skipped"][key] = p["failed"].pop(key); print("  건너뜀 목록:", key, flush=True)
                    else: queue.append(t)
                json.dump(p, open(PROG + ".tmp", "w"), indent=1); os.replace(PROG + ".tmp", PROG)
    man = {"grid": "EPSG:4326", "tile_deg": DEG, "px": PX, "res_deg": RES, "dem_samples": PX + 1, "dem_format": "float16-le-shuffle-zstd", "tiles": [{"lat": int(k.split("_")[0]), "lon": int(k.split("_")[1]), **v} for k, v in p["done"].items()]}
    os.makedirs(G_OUT, exist_ok=True); json.dump(man, open(os.path.join(G_OUT, "manifest.json"), "w"), indent=1)
if __name__ == "__main__": sys.exit(main())
