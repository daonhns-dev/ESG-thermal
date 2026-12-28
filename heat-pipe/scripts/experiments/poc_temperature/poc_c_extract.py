"""PoC 실험 C0-a: 반복 통과 쌍에서 대상 프레임과 정합 후보 프레임을 원본 .att에서 골라 로컬에 저장.

docs/POC_EXPERIMENT_C_DESIGN_20261224.md §2 C0·§4. 원본(E:\\heatpipe\\2026MMDD\\*.att/.atg)은 읽기만 한다.

- 쌍: poc_c_inventory.py의 repeat_pass_pairs.json. 통과 B = 날짜가 늦은 세션(주입 대상), A = 이른 세션(기준선)
- 분할: 개발용(임계값 결정) = DEV_PAIRS, 나머지는 평가용
- 대상 프레임(B): 같은 방향 공유 셀 안, 이동 중(5 s 변위 > 3 m), 10 s 이상 간격, 쌍별 할당량만큼 무작위 추출
  - 저장: t0 ± 4 (9장, 실험 A-T 누적용)
- 정합 후보(A): B 대상의 GPS 30 m 이내 + 진행 방향 차 < 45°, 3프레임 간격, 가까운 순 최대 40장
  - 정합 후 최적 프레임 주변 ±4는 C0-b에서 추가로 읽는다
- 저장: data/poc_c_20261224/<pair_id>/<B세션>_<t0>.npz (B_clip, B_idx, A_frames, A_idx, A_dist_m, 압축)
  + targets.csv, extract_config.json, 세션별 수평선 확인용 미리보기 PNG

실행 (heat-pipe/ 에서):
  ../heat/Scripts/python.exe scripts/experiments/poc_temperature/poc_c_extract.py \
      --pairs results/poc_C_repeat_20261224/inventory/repeat_pass_pairs.json --out data/poc_c_20261224
"""
import argparse
import csv
import json
import math
import sys
import time
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PROJECT_ROOT))
from datasets.att_atg_io import read_att_frame_raw, read_att_header, read_atg  # noqa: E402

RAW_ROOT = Path(r"E:\heatpipe")
RAW_GLOBS = ["202608??/*.atg", "datasets_TB/**/*.atg"]  # 8월 원본 + 10~12월 실증(1st/2nd/3rd)
SKIP_SESSIONS = {"20260824_000614"}  # 20260814 폴더 안 20260814_000614 복사본
_RAW_INDEX: dict = {}


def raw_path(session: str, ext: str) -> Path:
    """세션 이름 → 원본 파일 경로(.atg/.att). RAW_ROOT 아래 RAW_GLOBS에서 찾는다."""
    if not _RAW_INDEX:
        for g in RAW_GLOBS:
            for f in RAW_ROOT.glob(g):
                if f.stem not in SKIP_SESSIONS:
                    _RAW_INDEX.setdefault(f.stem, f.parent)
    return _RAW_INDEX[session] / f"{session}{ext}"


def to_celsius(raw: np.ndarray) -> np.ndarray:
    """raw → ℃. 10~12월 실증(datasets_TB)은 영하를 signed int16으로 저장한다(uint16로 읽으면 65,000대 = 약 654℃).
    8월 데이터는 전부 양수라 결과가 같다."""
    return raw.view(np.int16).astype(np.float32) / 100.0


def is_blank(raw: np.ndarray) -> bool:
    """업로드 실패 등 빈 프레임(raw 0이 절반 이상). 0.00℃ 화소 자체는 정상일 수 있다."""
    return bool((raw == 0).mean() > 0.5)


def att_frames(path: Path, header) -> int:
    """잘린 .att도 온전한 프레임 수까지만 센다."""
    return (path.stat().st_size - 8) // header.frame_bytes
SEED = 20261224
CELL_M = 25.0
HEADING_TOL = 45.0
K_HALF = 4
MIN_GAP_S = 10.0
CAND_RADIUS_M = 30.0
CAND_STRIDE = 3
CAND_MAX = 40
QUOTA = {"eval": 150, "dev": 30}  # 낮·밤 각각
MIN_PER_PAIR = 3
DEV_PAIRS = {("20260817_225314", "20260818_003507"), ("20260815_003601", "20260816_230532"),
             ("20260816_105136", "20260816_133301")}  # 밤 2쌍(같은 밤 1, 다른 날 1), 낮 1쌍


def load_track(session: str, lat0: float, lon0: float) -> dict:
    recs = read_atg(raw_path(session, ".atg"))
    att = raw_path(session, ".att")
    n_att = att_frames(att, read_att_header(att))  # 잘린 .att는 온전한 프레임까지만 사용
    idx = np.array([i for i, r in enumerate(recs) if abs(r.lat) > 1 and abs(r.lon) > 1 and i < n_att])
    la = np.array([recs[i].lat for i in idx])
    lo = np.array([recs[i].lon for i in idx])
    t = np.array([datetime.strptime(recs[i].timestamp[:19], "%Y-%m-%d %H:%M:%S").timestamp() for i in idx])
    x = (lo - lon0) * 111320 * math.cos(math.radians(lat0))
    y = (la - lat0) * 110540
    k = 60
    dx = np.r_[x[k:] - x[:-k], np.full(k, np.nan)]
    dy = np.r_[y[k:] - y[:-k], np.full(k, np.nan)]
    moving = np.hypot(dx, dy) > 3
    hd = np.degrees(np.arctan2(dx, dy))
    cell = list(zip((x // CELL_M).astype(int), (y // CELL_M).astype(int)))
    return dict(idx=idx, x=x, y=y, t=t, moving=moving, hd=hd, cell=cell, n_rec=min(len(recs), n_att))


def cell_heading(tr: dict) -> dict:
    acc = {}
    for c, h, m in zip(tr["cell"], tr["hd"], tr["moving"]):
        if m:
            acc.setdefault(c, []).append(h)
    return {c: float(np.degrees(np.angle(np.mean(np.exp(1j * np.radians(v)))))) for c, v in acc.items()}


def angdiff(a, b):
    return np.abs((np.asarray(a) - np.asarray(b) + 180) % 360 - 180)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pairs", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--dry-run", action="store_true", help="대상 선택만 하고 프레임은 읽지 않음")
    args = ap.parse_args()
    rng = np.random.default_rng(SEED)
    out = Path(args.out)
    if not args.dry_run:
        out.mkdir(parents=True, exist_ok=False)
    inv_cfg = json.loads((Path(args.pairs).parent / "inventory_config.json").read_text(encoding="utf-8"))
    lat0, lon0 = inv_cfg["origin"]
    pairs = json.loads(Path(args.pairs).read_text(encoding="utf-8"))

    tracks = {}
    for p in pairs:
        for s in (p["a"], p["b"]):
            if s not in tracks:
                tracks[s] = load_track(s, lat0, lon0)

    # 쌍별 후보 대상과 할당량
    plan = []
    for p in pairs:
        A, B = sorted([p["a"], p["b"]])  # 이름순 = 시간순, B = 늦은 쪽
        split = "dev" if (A, B) in DEV_PAIRS else "eval"
        ta, tb = tracks[A], tracks[B]
        ha, hb = cell_heading(ta), cell_heading(tb)
        same = {c for c in set(ha) & set(hb) if angdiff(ha[c], hb[c]) < HEADING_TOL}
        ok = [k for k in range(len(tb["idx"]))
              if tb["moving"][k] and tb["cell"][k] in same and K_HALF <= tb["idx"][k] < tb["n_rec"] - K_HALF]
        picks, last = [], -1e9
        for k in ok:
            if tb["t"][k] - last >= MIN_GAP_S:
                picks.append(k)
                last = tb["t"][k]
        plan.append(dict(tod=p["tod"], split=split, A=A, B=B, picks=picks, n_same=len(same)))
    for tod in ["night", "day"]:
        for split in ["eval", "dev"]:
            grp = [g for g in plan if g["tod"] == tod and g["split"] == split]
            tot = sum(g["n_same"] for g in grp)
            for g in grp:
                q = max(MIN_PER_PAIR, round(QUOTA[split] * g["n_same"] / tot)) if tot else 0
                g["quota"] = min(q, len(g["picks"]))
                g["chosen"] = sorted(rng.choice(g["picks"], size=g["quota"], replace=False).tolist()) if g["quota"] else []

    rows = []
    for g in plan:
        ta, tb = tracks[g["A"]], tracks[g["B"]]
        for k in g["chosen"]:
            d = np.hypot(ta["x"] - tb["x"][k], ta["y"] - tb["y"][k])
            okh = ta["moving"] & (angdiff(ta["hd"], tb["hd"][k]) < HEADING_TOL) & (d <= CAND_RADIUS_M)
            cand = np.where(okh)[0][::CAND_STRIDE]
            cand = cand[np.argsort(d[cand])][:CAND_MAX]
            cand = np.sort(cand)
            rows.append(dict(pair_id=f"{g['A']}__{g['B']}", tod=g["tod"], split=g["split"], A=g["A"], B=g["B"],
                             b_t0=int(tb["idx"][k]), a_idx=[int(ta["idx"][c]) for c in cand],
                             a_dist=[round(float(d[c]), 1) for c in cand], b_heading=round(float(tb["hd"][k]), 1)))
    rows = [r for r in rows if len(r["a_idx"]) >= 3]
    n_frames = sum(2 * K_HALF + 1 + len(r["a_idx"]) for r in rows)
    for tod in ["night", "day"]:
        for split in ["eval", "dev"]:
            sel = [r for r in rows if r["tod"] == tod and r["split"] == split]
            print(f"{tod:5s} {split:4s}: targets {len(sel)}, pairs {len({r['pair_id'] for r in sel})}, "
                  f"A candidates median {np.median([len(r['a_idx']) for r in sel]) if sel else 0:.0f}")
    print(f"frames to read: {n_frames} (~{n_frames * 221184 / 1e9:.1f} GB uncompressed)")
    if args.dry_run:
        return

    t_start = time.time()
    headers = {}
    def read(s, i):
        att = raw_path(s, ".att")
        if s not in headers:
            headers[s] = read_att_header(att)
        return read_att_frame_raw(att, i, headers[s])

    for n, r in enumerate(sorted(rows, key=lambda r: (r["B"], r["b_t0"]))):
        d = out / r["pair_id"]
        d.mkdir(exist_ok=True)
        b_idx = np.arange(r["b_t0"] - K_HALF, r["b_t0"] + K_HALF + 1)
        b_clip = np.stack([read(r["B"], int(i)) for i in b_idx])
        a_fr = np.stack([read(r["A"], i) for i in r["a_idx"]])
        np.savez_compressed(d / f"{r['B']}_{r['b_t0']:06d}.npz", B_clip=b_clip, B_idx=b_idx, A_frames=a_fr,
                            A_idx=np.array(r["a_idx"]), A_dist_m=np.array(r["a_dist"]))
        r["b_valid"] = not any(is_blank(f) for f in b_clip)
        r["a_valid_frac"] = round(float(np.mean([not is_blank(f) for f in a_fr])), 2)
        if n % 20 == 0:
            print(f"  {n}/{len(rows)} ({time.time() - t_start:.0f}s)", flush=True)

    with open(out / "targets.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["pair_id", "tod", "split", "A", "B", "b_t0", "b_heading", "n_a",
                                          "a_dist_min", "b_valid", "a_valid_frac"])
        w.writeheader()
        for r in rows:
            w.writerow({**{k: r[k] for k in ["pair_id", "tod", "split", "A", "B", "b_t0", "b_heading",
                                               "b_valid", "a_valid_frac"]},
                        "n_a": len(r["a_idx"]), "a_dist_min": min(r["a_dist"])})

    # 수평선(소실점) 행 육안 확인용: 세션마다 대상 프레임 1장, 20행 간격 눈금
    prev = out / "horizon_preview"
    prev.mkdir(exist_ok=True)
    for s in sorted({r["B"] for r in rows} | {r["A"] for r in rows}):
        r = next(r for r in rows if s in (r["A"], r["B"]))
        fr = to_celsius(read(s, r["b_t0"] if s == r["B"] else r["a_idx"][len(r["a_idx"]) // 2]))
        lo, hi = np.percentile(fr, [1, 99])
        img = cv2.applyColorMap(np.clip((fr - lo) / (hi - lo + 1e-6) * 255, 0, 255).astype(np.uint8), cv2.COLORMAP_INFERNO)
        img = cv2.resize(img, None, fx=2, fy=2, interpolation=cv2.INTER_NEAREST)
        for yy in range(0, 288, 20):
            cv2.line(img, (0, 2 * yy), (24, 2 * yy), (255, 255, 255), 1)
            cv2.putText(img, str(yy), (28, 2 * yy + 5), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 255, 255), 1)
        cv2.imwrite(str(prev / f"{s}.png"), img)

    cfg = dict(created="2026-12-24", seed=SEED, raw_root=str(RAW_ROOT), pairs=args.pairs, k_half=K_HALF,
               min_gap_s=MIN_GAP_S, cand_radius_m=CAND_RADIUS_M, cand_stride=CAND_STRIDE, cand_max=CAND_MAX,
               quota=QUOTA, dev_pairs=sorted(map(list, DEV_PAIRS)), n_targets=len(rows), n_frames=n_frames,
               runtime_s=round(time.time() - t_start))
    (out / "extract_config.json").write_text(json.dumps(cfg, indent=1), encoding="utf-8")
    print(f"done {len(rows)} targets, {n_frames} frames ({time.time() - t_start:.0f}s) -> {out}")


if __name__ == "__main__":
    main()
