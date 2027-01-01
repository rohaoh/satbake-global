#!/usr/bin/env python3
"""work/raw 의 원본으로 구름 없는 합성을 만들고 타일(KTX2, Float16 고도)로 굽는다. 결과: work/out/<지역>/ + manifest.json
 - 공항 팩(Sentinel-2 10 m): SCL 로 구름·그림자·포화 화소를 빼고 장면별 중앙값. 가장자리 2 km 는 알파로 페더(바탕과 섞임).
 - 고도: Copernicus DEM 30 m (반경 23 km), 타일당 257x257 Float16(가장자리 한 줄 겹침), 6×6 타일.
 - 바탕(240 m)과 전 세계 고도(240 m)는 지역 팩이 아니라 bake_global.py 가 따로 한 번만 굽는다.
"""
import glob, json, os, subprocess, sys, time
import numpy as np
from osgeo import gdal
from common import *
gdal.UseExceptions()
import shutil
TOKTX = os.environ.get("TOKTX") or (shutil.which("toktx") if sys.platform != "darwin" else None) or os.path.join(BIN, "toktx")
KTX = os.environ.get("KTX") or (shutil.which("ktx") if sys.platform != "darwin" else None) or os.path.join(BIN, "ktx")
ENV = dict(os.environ, DYLD_LIBRARY_PATH=BIN) if sys.platform == "darwin" else dict(os.environ)
def read(path, bands=None):
    ds = gdal.Open(path); n = ds.RasterCount
    return np.stack([ds.GetRasterBand(i + 1).ReadAsArray() for i in range(n)])
def write_png(path, arr):   # arr: (h,w,c) uint8
    h, w, c = arr.shape
    mem = gdal.GetDriverByName("MEM").Create("", w, h, c, gdal.GDT_Byte)
    for i in range(c): mem.GetRasterBand(i + 1).WriteArray(arr[:, :, i])
    gdal.GetDriverByName("PNG").CreateCopy(path, mem)
def _crash_note(png, out, i, r):
    """toktx 가 죽은 순간의 증거를 남긴다 (PNG 사본, 크기·수정시각, 다른 프로세스가 이 파일을 쥐고 있는지, stderr)."""
    try:
        d = os.path.join(HOME, "crash"); os.makedirs(d, exist_ok=True)
        st = os.stat(png); tag = os.path.basename(out).replace(".ktx2", "") + f"_try{i}_{int(time.time())}"
        ok = "?"
        try:
            ds = gdal.Open(png); ok = "열림 %dx%d" % (ds.RasterXSize, ds.RasterYSize); ds.ReadAsArray().sum()
        except Exception as e: ok = "PNG 읽기 실패 " + str(e)[:80]
        lsof = subprocess.run(["lsof", png], capture_output=True, text=True, close_fds=False).stdout.strip().replace("\n", " | ")[:300]
        import shutil; shutil.copy(png, os.path.join(d, tag + ".png"))
        open(os.path.join(d, "crash.log"), "a").write("%s rc=%s size=%d mtime=%s png=%s pid=%d lsof=[%s] stderr=%s\n" % (tag, r.returncode, st.st_size, time.strftime("%H:%M:%S", time.localtime(st.st_mtime)), ok, os.getpid(), lsof, (r.stderr or b"").decode()[-200:].replace("\n", " ")))
    except Exception as e:
        open(os.path.join(HOME, "crash_err.log"), "a").write(repr(e) + "\n")
def to_ktx2(png, out):
    # close_fds=False 여야 파이썬이 posix_spawn 으로 자식을 만든다. 기본(fork)은 GDAL/numpy 를 쓴 프로세스에서 자식이 exec 전에 SIGSEGV 로 죽는다 (echo 도 죽었다).
    """toktx 는 부하(메모리 압박) 중에 가끔 SIGSEGV 로 죽는다: 스레드를 2개로 제한(프로세스 여러 개가 코어를 과하게 잡지 않게)하고 최대 3번 다시 시도한다."""
    for i in range(4):       # 다시 시도할수록 보수적으로: 스레드 2 → 1 → 1(품질 낮춤 1) → 1(품질 0)
        cmd = [TOKTX, "--t2", "--threads", "2" if i == 0 else "1", "--encode", "uastc", "--uastc_quality", str([2, 2, 1, 0][i]), "--zcmp", "10", "--genmipmap", "--assign_oetf", "srgb", out, png]
        r = subprocess.run(cmd, env=ENV, capture_output=True, close_fds=False)
        if r.returncode == 0: return
        _crash_note(png, out, i, r)
        if os.path.exists(out): os.remove(out)
        time.sleep(3 * (i + 1))
    raise RuntimeError("toktx 실패 rc=%d %s" % (r.returncode, (r.stderr or b"").decode()[-120:]))
def fast_median(st):
    """(n,...) 배열의 NaN 을 뺀 중앙값. 정렬 후 유효 개수로 가운데를 집는다 (np.nanmedian 보다 빠르고 임시 배열이 적다). 전부 NaN 이면 NaN."""
    srt = np.sort(st, axis=0)                      # NaN 은 뒤로 간다
    cnt = (~np.isnan(st)).sum(axis=0)
    lo = np.maximum(cnt - 1, 0) // 2; hi = np.maximum(cnt, 1) // 2
    a = np.take_along_axis(srt, lo[None], axis=0)[0]; b = np.take_along_axis(srt, hi[None], axis=0)[0]
    m = (a + b) / 2; m[cnt == 0] = np.nan
    return m
def composite_s2(rg, strip=512):
    """SCL 로 구름·그림자·포화를 뺀 장면별 중앙값. 줄 단위(strip 줄)로 읽어 메모리를 일정하게 한다 (장면 수와 팩 반경에 거의 무관, 약 1~2 GB)."""
    tci = sorted(glob.glob(rg.raw("s2_*_tci.tif")))
    if not tci: return None
    dss = [(gdal.Open(p), gdal.Open(p.replace("_tci", "_scl"))) for p in tci]
    W = dss[0][0].RasterXSize; H = dss[0][0].RasterYSize
    out = np.zeros((3, H, W), np.uint8)
    for y in range(0, H, strip):
        h = min(strip, H - y); st = np.full((len(dss), 3, h, W), np.nan, np.float32)
        for i, (t, sc) in enumerate(dss):
            img = t.ReadAsArray(0, y, W, h).astype(np.float32); scl = sc.GetRasterBand(1).ReadAsArray(0, y, W, h)
            img[:, np.isin(scl, [0, 1, 3, 8, 9, 10, 11]) | (img.sum(0) == 0)] = np.nan; st[i] = img
        med = fast_median(st); del st
        hole = np.isnan(med)
        if hole.any():                                   # 모든 장면이 가려진 자리: 첫 장면 그대로
            first = dss[0][0].ReadAsArray(0, y, W, h).astype(np.float32); med = np.where(hole, first, med)
        out[:, y:y + h] = np.clip(np.nan_to_num(med), 0, 255).astype(np.uint8)
    return out
def tiles_color(img, layer, res_m, tile_px, half_m, outdir, alpha_edge_m=0.0):
    """img (3,h,w) uint8 → tile_px 정사각 타일들(KTX2). 반환: 타일 목록"""
    n_px = int(round(2 * half_m / res_m)); assert img.shape[1] == n_px, (img.shape, n_px)
    cols = n_px // tile_px; os.makedirs(outdir, exist_ok=True); out = []
    e = max(1, int(alpha_edge_m / res_m))
    def edge(i0): i = np.arange(i0, i0 + tile_px); return np.minimum(i, n_px - 1 - i).astype(np.float32)   # 가장자리까지 거리(1차원)
    for r in range(cols):
        for c in range(cols):
            t = img[:, r * tile_px:(r + 1) * tile_px, c * tile_px:(c + 1) * tile_px].transpose(1, 2, 0)
            if alpha_edge_m > 0:
                d = np.minimum(edge(r * tile_px)[:, None], edge(c * tile_px)[None, :]); t = np.concatenate([t, (np.clip(d / e, 0, 1) * 255).astype(np.uint8)[:, :, None]], axis=2)
            png = os.path.join(outdir, f"{c}_{r}.png"); write_png(png, np.ascontiguousarray(t))
            k = os.path.join(outdir, f"{c}_{r}.ktx2"); to_ktx2(png, k); os.remove(png); out.append({"col": c, "row": r, "file": os.path.relpath(k, OUT), "bytes": os.path.getsize(k)})
    return out
def write_f16z(path, t):
    """Float16 고도 타일: 바이트 분리(낮은 바이트 전부, 높은 바이트 전부) 뒤 Zstd 10단계. 앱 로더(SatDEM)가 같은 순서로 푼다."""
    b = t.astype("<f2").view(np.uint8).reshape(-1, 2); sh = np.ascontiguousarray(b.T).tobytes()
    from zcompat import zstd
    open(path, "wb").write(zstd.compress(sh, level=10))
def tiles_dem(rg, outdir):
    p = rg.raw("dem30.tif")
    if not os.path.exists(p): return None
    dem = read(p)[0]; dem = np.where(dem < -1000, 0, dem).astype(np.float32); n = dem.shape[0]
    span = 256; cols = int(np.ceil(n / span)); os.makedirs(outdir, exist_ok=True); out = []
    pad = np.pad(dem, ((0, 1), (0, 1)), mode="edge")
    for r in range(cols):
        for c in range(cols):
            t = pad[r * span:r * span + 257, c * span:c * span + 257]
            k = os.path.join(outdir, f"{c}_{r}.f16z"); write_f16z(k, t); out.append({"col": c, "row": r, "file": os.path.relpath(k, OUT), "min": float(t.min()), "max": float(t.max())})
    return out
def bake(rg):
    name = rg.name; base = rg.out(); os.makedirs(base, exist_ok=True)
    man = {"region": name, "lat0": rg.lat, "lon0": rg.lon, "proj": rg.proj, "axes": "x=east(m), z=-north(m)", "layers": []}
    pack = composite_s2(rg)
    if pack is not None:
        man["layers"].append({"id": "pack10", "kind": "color", "res_m": 10, "tile_px": 1024, "half_m": rg.half_pack, "feather_m": 2000,
                              "tiles": tiles_color(pack, "pack10", 10, 1024, rg.half_pack, os.path.join(base, "pack10"), 2000)})
    dt = tiles_dem(rg, os.path.join(base, "dem30"))
    if dt: man["layers"].append({"id": "dem30", "kind": "height", "res_m": 30, "tile_samples": 257, "span_m": 7680, "half_m": rg.half_dem, "format": "float16-le-shuffle-zstd", "tiles": dt})
    json.dump(man, open(os.path.join(base, "manifest.json"), "w"), indent=1)
    import ourairports; ourairports.build(name, rg.lat, rg.lon, rg.half_pack / 1000.0)   # 팩 반경 안의 공항·활주로 (OurAirports)
    return man
def verify(name):
    base = os.path.join(OUT, name); man = json.load(open(os.path.join(base, "manifest.json"))); bad = []
    for L in man["layers"]:
        for t in L["tiles"]:
            p = os.path.join(OUT, t["file"])
            if not os.path.exists(p): bad.append(p + " 없음"); continue
            if p.endswith(".ktx2"):       # 바다·단색 타일은 아주 작을 수 있다 (하한 500 B)
                if not (500 < os.path.getsize(p) < 8_000_000): bad.append(p + " 크기 이상"); continue
                if subprocess.run([KTX, "validate", p], capture_output=True, env=ENV, close_fds=False).returncode != 0: bad.append(p + " 검증 실패")
            elif p.endswith(".f16z"):     # 전부 0(바다)이면 수십 바이트까지 줄어든다: 풀어서 길이로 확인
                from zcompat import zstd; raw = zstd.decompress(open(p, "rb").read())
                if len(raw) != 257 * 257 * 2: bad.append(p + " 고도 길이 이상")
    return bad
if __name__ == "__main__":
    rg = RKSS if len(sys.argv) < 4 else Region(sys.argv[1], float(sys.argv[2]), float(sys.argv[3])); m = bake(rg); b = verify(rg.name)
    tot = sum(t.get("bytes", 0) for L in m["layers"] for t in L["tiles"]); print("구운 KTX2 합계 %.1f MB" % (tot / 1e6), "문제:", b or "없음")
