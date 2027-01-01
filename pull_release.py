#!/usr/bin/env python3
"""릴리스에 올라온 타일 묶음(g_*.tar)을 받아 로컬 결과물 폴더에 푼다. 몇 분마다 돌려 두면 올라오는 대로 가져온다.
사용: python3 pull_release.py [--once] [--dest 폴더] [--every 300]   (공개 저장소라 로그인이 필요 없다)"""
import argparse, json, os, sys, tarfile, time, urllib.request
REPO = "rohaoh/satbake-global"; TAG = "global-v1"
ap = argparse.ArgumentParser(); ap.add_argument("--once", action="store_true"); ap.add_argument("--every", type=int, default=300)
ap.add_argument("--dest", default=os.path.expanduser("~/Desktop/satbake_data/work/out")); a = ap.parse_args()
STATE = os.path.expanduser("~/Desktop/satbake_data/cloud_pulled.json")
def once():
    st = json.load(open(STATE)) if os.path.exists(STATE) else {"files": {}, "tiles": []}
    try: rel = json.load(urllib.request.urlopen(f"https://api.github.com/repos/{REPO}/releases/tags/{TAG}", timeout=60))
    except Exception as e: print("릴리스 조회 실패:", e); return 0
    n = 0
    for asset in rel.get("assets", []):
        nm = asset["name"]
        if not nm.startswith("g_") or not nm.endswith(".tar") or st["files"].get(nm) == asset["updated_at"]: continue
        tmp = os.path.join(a.dest, nm + ".part")
        urllib.request.urlretrieve(asset["browser_download_url"], tmp)
        with tarfile.open(tmp) as tf:
            names = [m.name for m in tf.getmembers() if m.isfile()]
            tf.extractall(a.dest, filter="data")
        os.remove(tmp); st["files"][nm] = asset["updated_at"]
        st["tiles"] += sorted({os.path.basename(x).rsplit(".", 1)[0] for x in names if "/base240/" in x})
        json.dump(st, open(STATE + ".tmp", "w")); os.replace(STATE + ".tmp", STATE)
        print(time.strftime("%H:%M:%S"), "받음", nm, asset["size"] // 1048576, "MB,", len(names) // 2, "타일", flush=True); n += 1
    return n
while True:
    once()
    if a.once: break
    time.sleep(a.every)
