#!/usr/bin/env python3
"""지역 원본을 필요한 창(window)만 받아 work/raw 에 지역 좌표계 GeoTIFF 로 저장한다 (COG 범위 읽기). 파일 이름 접두사 = 지역 이름."""
import glob, json, os, sys, time, urllib.request
from osgeo import gdal
from common import *
import fetch_list
gdal.UseExceptions()
gdal.SetConfigOption("GDAL_HTTP_MAX_RETRY", "6"); gdal.SetConfigOption("GDAL_HTTP_RETRY_DELAY", "5")
gdal.SetConfigOption("GDAL_DISABLE_READDIR_ON_OPEN", "EMPTY_DIR"); gdal.SetConfigOption("CPL_VSIL_CURL_ALLOWED_EXTENSIONS", ".tif,.TIF")
def warp(rg, dst, srcs, half, res, dtype, resample, nodata):
    if os.path.exists(dst): return
    opts = gdal.WarpOptions(format="GTiff", dstSRS=rg.proj, outputBounds=(-half, -half, half, half), xRes=res, yRes=res, resampleAlg=resample, outputType=dtype,
                            dstNodata=nodata, creationOptions=["COMPRESS=DEFLATE", "TILED=YES", "BIGTIFF=IF_SAFER"], multithread=True, warpMemoryLimit=512)
    for i in range(4):
        try: gdal.Warp(dst + ".part", srcs, options=opts); os.replace(dst + ".part", dst); return
        except Exception as e:
            if os.path.exists(dst + ".part"): os.remove(dst + ".part")
            if i == 3: raise
            time.sleep(20 * (i + 1))     # 요청 제한·일시 오류: 기다렸다 다시
def vs(u): return "/vsicurl/" + u
THREADS = int(os.environ.get("SAT_THREADS", "6"))     # 지역 하나 안에서 동시에 받는 파일 수 (연결 총수 ≈ SAT_FETCH × SAT_THREADS)
def s2(rg, threads=None):
    threads = threads or THREADS
    jobs = []
    for sid, date, vis, scl in fetch_list.s2(rg):
        jobs.append((rg.raw(f"s2_{sid}_tci.tif"), vs(vis), gdal.GDT_Byte, "bilinear"))
        jobs.append((rg.raw(f"s2_{sid}_scl.tif"), vs(scl), gdal.GDT_Byte, "near"))
    import concurrent.futures as cf
    def one(j):
        try: warp(rg, j[0], j[1], rg.half_pack, 10, j[2], j[3], 0); return True
        except Exception: return False
    with cf.ThreadPoolExecutor(threads) as ex:       # 원격 읽기 대기가 대부분이라 스레드로 겹친다 (GDAL 은 Warp 중 GIL 을 놓는다)
        ok = list(ex.map(one, jobs))
    # 장면은 (tci, scl) 쌍이다: 한쪽이라도 실패한 장면은 버린다. 쓸 수 있는 장면이 3장 미만이면 실패로 올린다
    good = 0
    for i in range(0, len(jobs), 2):
        if ok[i] and ok[i + 1]: good += 1
        else:
            for j in jobs[i:i + 2]:
                if os.path.exists(j[0]): os.remove(j[0])
    if good < 2: raise RuntimeError(f"쓸 수 있는 Sentinel-2 장면 {good}장")
def dem(rg):
    dst = rg.raw("dem30.tif")
    if os.path.exists(dst): return
    ok = []
    for u in fetch_list.dem(rg):      # 바다 위 타일은 버킷에 없다. 일시 오류로 없다고 착각하지 않게 3번 확인한다
        for i in range(3):
            try: gdal.Open(vs(u)); ok.append(vs(u)); break
            except Exception: time.sleep(3)
    if ok: warp(rg, dst, ok, rg.half_dem, 30, gdal.GDT_Float32, "bilinear", -9999)
    else:                             # 범위 전체가 바다: 고도 0 m 로 채운다 (층이 없으면 앱이 지형을 못 만든다)
        n = int(round(2 * rg.half_dem / 30)); ds = gdal.GetDriverByName("GTiff").Create(dst, n, n, 1, gdal.GDT_Float32, ["COMPRESS=DEFLATE"]); ds.GetRasterBand(1).Fill(0); ds = None
def fetch_region(rg):
    dem(rg); s2(rg)
    return True
if __name__ == "__main__":
    rg = RKSS if len(sys.argv) < 4 else Region(sys.argv[1], float(sys.argv[2]), float(sys.argv[3])); print(fetch_region(rg))
