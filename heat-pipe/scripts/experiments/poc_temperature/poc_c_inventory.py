"""PoC 실험 C 준비: 원본 .atg(GPS) 전체에서 반복 통과 구간 집계 (docs/POC_EXPERIMENT_C_DESIGN_20261224.md §1).

원본 폴더(E:\\heatpipe\\2026MMDD\\*.atg/.att)를 읽기만 한다. .att는 헤더와 표본 프레임 5장만 읽어 빈 프레임(raw 0) 세션을 거른다.
- 세션: GPS 유효 레코드 ≥ 300. 낮/밤은 시작 시각(19~06시 = 밤)
- 원본: E:\heatpipe\202608??\*.atg + E:\heatpipe\datasets_TB\**\*.atg (poc_c_extract.RAW_GLOBS)
- 셀: 25 m 격자 (GPS 오차 5~30 m)
- 같은 방향: 셀 안 평균 진행 방향 차 < 45° (5 s 변위 기준, 3 m 미만 이동은 제외)
- 쌍: 같은 낮/밤, 시작 시각 --min-gap-h(기본 1시간) 이상 차이(같은 주행을 나눈 파일 제외), 같은 방향 공유 셀 ≥ 10
  --same-night-only: 같은 밤(정오 기준)·같은 날 쌍만 (카메라 장착이 같아 정합이 쉬움)

실행 (heat-pipe/ 에서):
  ../heat/Scripts/python.exe scripts/experiments/poc_temperature/poc_c_inventory.py --out results/poc_C_repeat_20261224/inventory
"""
import argparse
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PROJECT_ROOT))
from datasets.att_atg_io import read_att_frame_raw, read_att_header, read_atg  # noqa: E402
import scripts.experiments.poc_temperature.poc_c_extract as X  # noqa: E402

RAW_ROOT = Path(r"E:\heatpipe")
CELL_M = 25.0
MIN_GPS = 300
HEADING_TOL = 45.0
MIN_PAIR_CELLS = 10
SKIP = {"20260824_000614"}  # 20260814 폴더 안 20260814_000614 복사본(크기 동일)


def tod_of(ts: str) -> str:
    hh = int(ts[11:13])
    return "night" if (hh >= 19 or hh < 6) else "day"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw-root", default=str(RAW_ROOT))
    ap.add_argument("--out", required=True)
    ap.add_argument("--min-gap-h", type=float, default=1.0, help="쌍의 시작 시각 최소 차(시간)")
    ap.add_argument("--same-night-only", action="store_true", help="같은 밤/같은 날(정오 기준 12시간 이동) 안의 쌍만")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=False)

    sess = {}
    X.RAW_ROOT = Path(args.raw_root)
    atgs = sorted({f.stem: f for g in X.RAW_GLOBS for f in Path(args.raw_root).glob(g)}.values(), key=lambda f: f.stem)
    for atg in atgs:
            name = atg.stem
            if name in SKIP:
                continue
            att = atg.with_suffix(".att")
            n_att = X.att_frames(att, read_att_header(att))  # 잘린 .att: 영상이 있는 GPS 구간까지만
            recs = [r for i, r in enumerate(read_atg(atg)) if abs(r.lat) > 1 and abs(r.lon) > 1 and i < n_att]
            if len(recs) < MIN_GPS:
                continue
            att = atg.with_suffix(".att")
            h = read_att_header(att)
            n = X.att_frames(att, h)
            idx = np.linspace(0, n - 1, 7).astype(int)[1:-1]
            valid = sum(int(not X.is_blank(read_att_frame_raw(att, int(i), h))) for i in idx)
            sess[name] = dict(recs=recs, tod=tod_of(recs[0].timestamp), start=recs[0].timestamp,
                              n_att=n, valid=valid, avi=atg.with_suffix(".avi").exists())

    lat0 = float(np.mean([r.lat for v in sess.values() for r in v["recs"]]))
    lon0 = float(np.mean([r.lon for v in sess.values() for r in v["recs"]]))
    heading = {}
    for s, v in sess.items():
        la = np.array([r.lat for r in v["recs"]])
        lo = np.array([r.lon for r in v["recs"]])
        x = (lo - lon0) * 111320 * math.cos(math.radians(lat0))
        y = (la - lat0) * 110540
        k = 60  # 약 5 s (프레임 5~15 fps)
        dx = np.r_[x[k:] - x[:-k], np.full(k, np.nan)]
        dy = np.r_[y[k:] - y[:-k], np.full(k, np.nan)]
        moving = np.hypot(dx, dy) > 3
        hd = np.degrees(np.arctan2(dx, dy))
        cell = defaultdict(list)
        for cx, cy, hh, m in zip((x // CELL_M).astype(int), (y // CELL_M).astype(int), hd, moving):
            if m:
                cell[(int(cx), int(cy))].append(hh)
        heading[s] = {c: float(np.degrees(np.angle(np.mean(np.exp(1j * np.radians(a)))))) for c, a in cell.items()}
        v["n_cells"] = len(heading[s])

    ok = [s for s, v in sess.items() if v["valid"] == 5]
    summary, pairs_out = {}, []
    for tod in ["night", "day"]:
        S = [s for s in ok if sess[s]["tod"] == tod]
        uniq = set()
        for i, a in enumerate(S):
            for b in S[i + 1:]:
                ta, tb = sess[a]["start"], sess[b]["start"]
                gap_h = abs((np.datetime64(ta.replace(" ", "T")) - np.datetime64(tb.replace(" ", "T"))) / np.timedelta64(1, "h"))
                if gap_h < args.min_gap_h:
                    continue
                if args.same_night_only:
                    da = (np.datetime64(ta.replace(" ", "T")) - np.timedelta64(12, "h")).astype("datetime64[D]")
                    db = (np.datetime64(tb.replace(" ", "T")) - np.timedelta64(12, "h")).astype("datetime64[D]")
                    if tod == "night" and da != db:
                        continue
                    if tod == "day" and ta[:10] != tb[:10]:
                        continue
                common = set(heading[a]) & set(heading[b])
                same = [c for c in common if abs((heading[a][c] - heading[b][c] + 180) % 360 - 180) < HEADING_TOL]
                if len(same) >= MIN_PAIR_CELLS:
                    pairs_out.append(dict(tod=tod, a=a, b=b, gap_h=round(float(gap_h), 1),
                                          same_dir_cells=len(same), shared_cells=len(common)))
                    uniq |= set(same)
        summary[tod] = dict(valid_sessions=len(S), pairs=sum(p["tod"] == tod for p in pairs_out),
                            unique_same_dir_cells=len(uniq), approx_km=round(len(uniq) * CELL_M / 1000, 1))

    inv = {s: {k: v[k] for k in ["tod", "start", "n_att", "valid", "avi", "n_cells"]} | {"n_gps": len(v["recs"])}
           for s, v in sess.items()}
    (out / "raw_session_inventory.json").write_text(json.dumps(inv, indent=1), encoding="utf-8")
    pairs_out.sort(key=lambda p: (p["tod"], -p["same_dir_cells"]))
    (out / "repeat_pass_pairs.json").write_text(json.dumps(pairs_out, indent=1), encoding="utf-8")
    cfg = dict(created="2026-12-24", raw_root=args.raw_root, cell_m=CELL_M, min_gps=MIN_GPS, heading_tol=HEADING_TOL,
               min_pair_cells=MIN_PAIR_CELLS, min_gap_h=args.min_gap_h, same_night_only=args.same_night_only, origin=[lat0, lon0], summary=summary,
               blank_sessions=[s for s, v in sess.items() if v["valid"] < 5])
    (out / "inventory_config.json").write_text(json.dumps(cfg, indent=1), encoding="utf-8")
    print(json.dumps(summary, indent=1))
    print("blank:", cfg["blank_sessions"])
    print("->", out)


if __name__ == "__main__":
    main()
