#!/usr/bin/env python3
"""GitHub Actions 한 작업(shard)이 전 세계 바탕 타일 일부를 굽고, 묶음(tar)을 릴리스에 올린다.
사용: run_shard.py <shard> <of>   환경변수: SHARD_HOURS(기본 5.5), WORKERS(기본 3), BUNDLE(기본 120 타일), NO_UPLOAD=1(시험용), LIMIT(시험용 타일 수), TAG(기본 global-v1)"""
import os, sys, time, subprocess, tarfile, concurrent.futures as cf
import bake_global as g
from common import *
if __name__ == "__main__":  # 프로세스 풀 자식이 이 파일을 다시 가져올 때 본문이 다시 돌지 않게
    shard, of = int(sys.argv[1]), int(sys.argv[2])
    # 작업은 355분에 강제 종료된다(GitHub 한도 6시간). 마무리(굽던 타일 + 마지막 묶음 업로드) 여유를 위해 5.6시간을 넘기지 못하게 막는다
    deadline = time.time() + min(float(os.environ.get("SHARD_HOURS", "5.5")), 5.6) * 3600
    workers = int(os.environ.get("WORKERS", "3")); bundle_n = int(os.environ.get("BUNDLE", "120")); tag = os.environ.get("TAG", "global-v1")
    ex = set(open("exclude.txt").read().split()) if os.path.exists("exclude.txt") else set()
    RUN = os.environ.get("GITHUB_RUN_ID", "local")           # 묶음 이름에 실행 번호를 넣어 다음 실행이 이전 묶음을 덮어쓰지 않게 한다
    extra = set()      # 나눠 맡는 기준(ex)은 exclude.txt 만: 같은 실행의 다른 작업·대체 작업이 같은 조각을 갖게 한다. 이미 올라온 타일(extra)은 조각을 나눈 뒤에 뺀다
    if os.environ.get("DONE_TILES", "").split():             # 준비 작업이 한 번 읽어 넘겨 준 목록(작업마다 API 를 부르면 토큰 호출 한도가 찬다)
        extra = set(os.environ["DONE_TILES"].split()); print("이미 올라온 타일(준비 작업이 넘겨 줌)", len(extra), "/ 나눔 기준 exclude.txt", len(ex), flush=True)
    elif ex:                                                 # 저장소의 exclude.txt(이미 구운 타일)로 충분하면 API 를 부르지 않는다
        print("제외 타일(exclude.txt)", len(ex), flush=True)
    elif not os.environ.get("NO_UPLOAD"):                    # 이전 실행들이 릴리스에 올린 타일 목록을 읽어 그 타일은 건너뛴다
        d = os.path.join(HOME, "prev"); os.makedirs(d, exist_ok=True)
        import random
        repo = os.environ.get("GITHUB_REPOSITORY", "")
        def expected_lists():     # 릴리스에 실제로 올라온 타일 목록 파일 수(페이지를 넘겨 전부 센다)
            r = subprocess.run(["gh", "api", "--paginate", f"repos/{repo}/releases/tags/{tag}", "--jq", ".id"], capture_output=True, text=True)
            rid = r.stdout.split()[0] if r.returncode == 0 and r.stdout.split() else None
            if not rid: return None
            r = subprocess.run(["gh", "api", "--paginate", f"repos/{repo}/releases/{rid}/assets?per_page=100", "--jq", ".[].name"], capture_output=True, text=True)
            return sum(1 for n in r.stdout.split() if n.startswith("tiles_")) if r.returncode == 0 else None
        ok = False
        for attempt in range(8):    # 동시에 20개 작업이 요청해 실패하면 목록을 못 읽고 이미 구운 타일을 처음부터 다시 굽는다 → 끝까지 확인하고 실패하면 작업을 멈춘다
            rc = subprocess.run(["gh", "release", "download", tag, "--pattern", "tiles_*.txt", "--dir", d, "--clobber"]).returncode
            want = expected_lists(); have = sum(1 for f in os.listdir(d) if f.startswith("tiles_"))
            print(f"타일 목록 읽기 시도 {attempt + 1}: rc={rc} 릴리스 {want}개, 받음 {have}개", flush=True)
            if rc == 0 and want is not None and have >= want: ok = True; break
            time.sleep(15 * (attempt + 1) + random.random() * 20)
        if not ok: sys.exit("타일 목록을 못 읽어 이미 구운 타일을 다시 굽게 될 수 있어 멈춘다")
        for f in os.listdir(d):
            if f.startswith("tiles_"): ex |= set(open(os.path.join(d, f)).read().split())
        print("제외 타일(이전 실행 포함)", len(ex), flush=True)
    tiles =[t for t in g.land_tiles() if f"{t[0]}_{t[1]}" not in ex]
    mine = [t for i, t in enumerate(tiles) if i % of == shard]
    mine = [t for t in mine if f"{t[0]}_{t[1]}" not in extra]
    if os.environ.get("LIMIT"): mine = mine[:int(os.environ["LIMIT"])]
    print(f"shard {shard}/{of}: 전체 {len(tiles)} 중 {len(mine)} 타일", flush=True)
    seq = 0; pending = []; failed = []; last_flush = time.time(); last_mem = 0.0
    def flush():
        global seq, pending, last_flush
        if not pending: return
        name = os.path.join(HOME, f"g_{RUN}_{shard:02d}_{seq:03d}.tar"); seq += 1
        lst = name.replace("/g_", "/tiles_").replace(".tar", ".txt"); open(lst, "w").write("\n".join(pending) + "\n")
        with tarfile.open(name, "w") as tf:
            for k in pending:
                for sub, ext in (("base240", "ktx2"), ("dem240", "f16z")): tf.add(os.path.join(g.G_OUT, sub, f"{k}.{ext}"), arcname=f"_global/{sub}/{k}.{ext}")
        print("묶음", name, os.path.getsize(name) // 1048576, "MB", len(pending), "타일", flush=True)
        if not os.environ.get("NO_UPLOAD"):
            for i in range(5):
                # 타일 목록은 묶음이 올라간 뒤에 올린다: 목록이 있으면 그 타일은 릴리스에 확실히 있다
                if subprocess.run(["gh", "release", "upload", tag, name, "--clobber"]).returncode == 0 and subprocess.run(["gh", "release", "upload", tag, lst, "--clobber"]).returncode == 0: break
                time.sleep(30 * (i + 1))
            else:      # 올리지 못해도 타일은 지우지 않고 다음 묶음에 다시 담는다 (러너가 갑자기 꺼지지 않는 한 잃지 않는다)
                print("업로드 실패, 다음에 다시 시도", name, flush=True); os.remove(name); os.remove(lst); last_flush = time.time(); return
            os.remove(name); os.remove(lst)
            for k in pending:
                for sub, ext in (("base240", "ktx2"), ("dem240", "f16z")): os.remove(os.path.join(g.G_OUT, sub, f"{k}.{ext}"))
        pending = []; last_flush = time.time()
    def res():
        try:
            mi = {l.split(":")[0]: int(l.split()[1]) for l in open("/proc/meminfo")}; import shutil
            return f"[메모리 남음 {mi['MemAvailable']//1024}/{mi['MemTotal']//1024} MB, 디스크 남음 {shutil.disk_usage(HOME).free//2**30} GB, 부하 {os.getloadavg()[0]:.1f}]"
        except Exception: return ""
    tries = {}
    queue = list(mine); active = {}
    import multiprocessing as mp
    # 굽는 프로세스를 타일 3개마다 새로 만든다: 5개 작업이 모두 36~39번째 타일(프로세스당 12~13개)에서 죽었으므로 프로세스 안에 쌓이는 메모리가 원인으로 의심된다
    with cf.ProcessPoolExecutor(workers, mp_context=mp.get_context("spawn"), max_tasks_per_child=int(os.environ.get("TASKS_PER_CHILD", "3"))) as pool:
        while (queue and time.time() < deadline - 900) or active:
            while queue and len(active) < workers and time.time() < deadline - 900: t = queue.pop(0); active[pool.submit(g.work, t)] = t
            if not active: break
            done, _ = cf.wait(active, timeout=120, return_when=cf.FIRST_COMPLETED)
            if time.time() - last_mem > 240:       # 러너가 꺼지는 원인을 찾기 위한 기록: 남은 메모리·디스크, 굽는 프로세스 수
                last_mem = time.time()
                try:
                    mi = {l.split(":")[0]: int(l.split()[1]) for l in open("/proc/meminfo")}; import shutil
                    print(f"[자원] 메모리 남음 {mi['MemAvailable']//1024} MB / {mi['MemTotal']//1024} MB, 디스크 남음 {shutil.disk_usage(HOME).free//2**30} GB, 부하 {os.getloadavg()[0]:.1f}", flush=True)
                except Exception: pass
            for fu in done:
                t = active.pop(fu); k = f"{t[0]}_{t[1]}"
                try: fu.result(); pending.append(k); print("완료", k, res(), flush=True)
                except Exception as e:
                    tries[k] = tries.get(k, 0) + 1; print("실패", k, tries[k], str(e)[:120], flush=True)
                    if tries[k] < 3: queue.append(t)
                    else: failed.append(k)
            # 묶음이 차거나, 마지막 업로드로부터 5분이 지나면 올린다: 러너가 강제로 꺼져도(실제로 일어남) 잃는 양을 몇 분 치로 줄인다
            if len(pending) >= bundle_n or (pending and time.time() - last_flush > 300): flush()
    flush()
    left = [f"{t[0]}_{t[1]}" for t in queue]
    rep = os.path.join(HOME, f"report_{RUN}_{shard:02d}.txt")
    open(rep, "w").write(f"failed {' '.join(failed)}\nleft {' '.join(left)}\n")
    print("끝: 실패", failed, "남음", len(left), flush=True)
    if not os.environ.get("NO_UPLOAD"): subprocess.run(["gh", "release", "upload", tag, rep, "--clobber"])
