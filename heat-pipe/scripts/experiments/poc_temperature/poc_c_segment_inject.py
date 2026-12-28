"""PoC 실험 C-seg 주입: 밤 25 m 구간 단위 기준선의 합성 발열 탐지 한계 실측 (docs/POC_EXPERIMENT_C_DESIGN_20261224.md §8).

poc_c_segment.py(재현성)의 후속. 픽셀 정합 없이 구간 값만 비교한다.
- 대상: 밤 쌍(repeat_pass_pairs.json)의 세션·같은 방향 공유 셀. 이동 중 프레임 FRAME_STRIDE 간격, 빈 프레임 제외
- 노면 띠: 행 200~287, 열 96~287 (℃)
- 합성 발열: 진행 방향으로 긴 띠(배관 위 지표 가정). 열 방향 가우시안, 폭 = FWHM(m) × PX_PER_M.
  셀마다 띠 중심 열을 무작위(띠 가운데 60%)로 고정하고 그 셀의 모든 프레임에 같은 ΔT로 더한다.
  PX_PER_M은 띠 가운데 행(244)에서 수평선 행 70(밤 세션 육안 대표값), 장착 높이 1.8 m 가정 → 약 97 px/m
- 구간 통계: S1 = 띠 ℃ 중앙값, S2 = 열 중앙값 분포의 90 백분위 − 띠 중앙값 (좁은 띠에 민감)
  셀 값 = 셀 안 프레임 통계의 중앙값 (프레임 ≥ MIN_FRAMES)
- 판정:
  (P) 쌍 기준선: 상대값(셀 값 − 그 세션 공통 셀 중앙값)의 B − A 잔차. 임계 = 주입 없는 잔차의 robust 3σ(쌍별).
      셀 하나씩 B에 주입해 잔차가 임계를 넘으면 탐지
  (M) 여러 밤 기준선: 3개 이상 서로 다른 밤에 관측된 셀에서, 한 밤을 시험(B), 나머지 밤 상대값 중앙값을 기준선으로.
      임계 = 주입 없는 (B − 기준선) 잔차의 robust 3σ(전체 합산)
  (C) 공정 비교: (M)과 같은 시험 셀·세션 전체 중앙값 정규화에서 기준선 없음/가장 가까운 다른 밤 1회/여러 밤 중앙값을
      같은 경험 오탐률(1%·2.5%, 같은 표본에서 맞춘 분위수)로 비교 → baseline_same_fp_compare.csv
- raw는 signed int16으로 해석(poc_c_extract.to_celsius). 빈 프레임 = raw 0이 절반 이상
원본(E:\\heatpipe)은 읽기만 한다. 띠 영상은 out 폴더에 캐시(bands.npz)로 저장.

실행 (heat-pipe/ 에서):
  ../heat/Scripts/python.exe scripts/experiments/poc_temperature/poc_c_segment_inject.py \
      --pairs results/poc_C_repeat_20261224/inventory/repeat_pass_pairs.json --out results/poc_C_repeat_20261224/segment_inject_v1
"""
import argparse
import json
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PROJECT_ROOT))
from datasets.att_atg_io import read_att_frame_raw, read_att_header  # noqa: E402
from scripts.experiments.poc_temperature.poc_c_extract import (  # noqa: E402
    HEADING_TOL, angdiff, cell_heading, is_blank, load_track, raw_path, to_celsius,
)

SEED = 20261224
FRAME_STRIDE = 5
MIN_FRAMES = 4
ROWS, COLS = (200, 288), (96, 288)
PX_PER_M = (244 - 70) / 1.8
DELTAS = [0.5, 1.0, 2.0, 3.0, 5.0]
WIDTHS_M = [1.0, 2.0, 3.0]
K_SIGMA = 3.0


def robust_sd(x):
    x = np.asarray(x, float)
    x = x[np.isfinite(x)]
    return float(1.4826 * np.median(np.abs(x - np.median(x)))) if len(x) else np.nan


def night_key(session: str) -> str:
    t = datetime.strptime(session, "%Y%m%d_%H%M%S") - timedelta(hours=12)
    return t.strftime("%Y%m%d")


def strip(width_m: float, center: float, ncol: int) -> np.ndarray:
    sig = width_m * PX_PER_M / 2.3548
    x = np.arange(ncol)
    return np.exp(-0.5 * ((x - center) / sig) ** 2).astype(np.float32)


def frame_stats(band: np.ndarray) -> tuple[float, float]:
    med = float(np.median(band))
    colmed = np.median(band, axis=0)
    return med, float(np.percentile(colmed, 90) - med)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pairs", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    t0 = time.time()
    rng = np.random.default_rng(SEED)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=False)
    inv_cfg = json.loads((Path(args.pairs).parent / "inventory_config.json").read_text(encoding="utf-8"))
    lat0, lon0 = inv_cfg["origin"]
    pairs = [p for p in json.loads(Path(args.pairs).read_text(encoding="utf-8")) if p["tod"] == "night"]

    tracks, need = {}, defaultdict(set)
    for p in pairs:
        for s in (p["a"], p["b"]):
            if s not in tracks:
                tracks[s] = load_track(s, lat0, lon0)
        ha, hb = cell_heading(tracks[p["a"]]), cell_heading(tracks[p["b"]])
        p["cells"] = {c for c in set(ha) & set(hb) if angdiff(ha[c], hb[c]) < HEADING_TOL}
        need[p["a"]] |= p["cells"]
        need[p["b"]] |= p["cells"]

    # 1) 띠 영상 읽기
    bands, meta = [], []
    for s, cells in need.items():
        tr = tracks[s]
        att = raw_path(s, ".att")
        h = read_att_header(att)
        by_cell = defaultdict(list)
        for k in range(len(tr["idx"])):
            if tr["moving"][k] and tr["cell"][k] in cells:
                by_cell[tr["cell"][k]].append(int(tr["idx"][k]))
        for c, idxs in by_cell.items():
            for i in idxs[::FRAME_STRIDE]:
                raw = read_att_frame_raw(att, i, h)
                if is_blank(raw):
                    continue
                bands.append(raw[ROWS[0]:ROWS[1], COLS[0]:COLS[1]])
                meta.append((s, f"{c[0]}_{c[1]}", i))
        print(f"  {s}: cells {len(by_cell)} ({time.time() - t0:.0f}s)", flush=True)
    bands = np.stack(bands)
    np.savez_compressed(out / "bands.npz", bands=bands)
    meta = pd.DataFrame(meta, columns=["session", "cell", "frame"])
    meta.to_csv(out / "bands_index.csv", index=False)
    ncol = bands.shape[2]

    # 2) 셀별 주입 중심(셀마다 고정), 조건별 셀 값
    cells_all = sorted(meta.cell.unique())
    centers = {c: float(rng.uniform(0.2 * ncol, 0.8 * ncol)) for c in cells_all}
    conds = [(0.0, 0.0)] + [(w, d) for w in WIDTHS_M for d in DELTAS]
    recs = []
    for (s, c), g in meta.groupby(["session", "cell"]):
        if len(g) < MIN_FRAMES:
            continue
        fb = to_celsius(bands[g.index.values])
        for w, d in conds:
            add = d * strip(w, centers[c], ncol)[None, None, :] if d > 0 else 0.0
            st = np.array([frame_stats(f) for f in (fb + add)])
            recs.append(dict(session=s, cell=c, width_m=w, delta=d, n=len(g),
                             S1=float(np.median(st[:, 0])), S2=float(np.median(st[:, 1]))))
    cv = pd.DataFrame(recs)
    cv.to_csv(out / "cell_values.csv", index=False)
    base = cv[cv.delta == 0].set_index(["session", "cell"])
    print(f"cell values {len(base)} ({time.time() - t0:.0f}s)", flush=True)

    def rel(stat, sess, cells):
        v = base.loc[[(sess, c) for c in cells], stat]
        return v.values - np.median(v.values)

    # 3) (P) 쌍 기준선
    prow = []
    for p in pairs:
        cells = sorted({f"{c[0]}_{c[1]}" for c in p["cells"]}
                       & set(base.loc[p["a"]].index) & set(base.loc[p["b"]].index)) if (
            p["a"] in base.index.get_level_values(0) and p["b"] in base.index.get_level_values(0)) else []
        if len(cells) < 5:
            continue
        for stat in ["S1", "S2"]:
            ra, rb = rel(stat, p["a"], cells), rel(stat, p["b"], cells)
            medb = np.median(base.loc[[(p["b"], c) for c in cells], stat].values)
            null = rb - ra
            thr = K_SIGMA * robust_sd(null)
            null_fp = float(np.mean(null > thr))
            for w in WIDTHS_M:
                for d in DELTAS:
                    inj = cv[(cv.session == p["b"]) & (cv.width_m == w) & (cv.delta == d)].set_index("cell")[stat]
                    resid = inj[cells].values - medb - ra  # 주입 셀만 바뀐다고 보고 B 중앙값은 주입 전 값 사용
                    prow.append(dict(a=p["a"], b=p["b"], gap_h=p["gap_h"], stat=stat, n_cells=len(cells),
                                     thr=round(thr, 3), null_fp=round(null_fp, 3), width_m=w, delta=d,
                                     detect=round(float(np.mean(resid > thr)), 3)))
    P = pd.DataFrame(prow)
    P.to_csv(out / "pair_detection.csv", index=False)

    # 4) (M) 여러 밤 기준선
    b0 = base.reset_index()
    b0["night"] = b0.session.map(night_key)
    for stat in ["S1", "S2"]:
        b0[f"rel_{stat}"] = b0[stat] - b0.groupby("session")[stat].transform("median")
    multi = b0.groupby("cell").night.nunique()
    mcells = multi[multi >= 3].index
    mrows, nulls = [], {"S1": [], "S2": []}
    tests = []
    for c in mcells:
        g = b0[b0.cell == c]
        # 같은 밤 여러 세션이면 그 밤 대표 = 중앙값
        for night, gn in g.groupby("night"):
            others = g[g.night != night]
            if others.night.nunique() < 2:
                continue
            s_test = gn.session.iloc[0]
            for stat in ["S1", "S2"]:
                ref = others.groupby("night")[f"rel_{stat}"].median().median()
                nulls[stat].append(float(gn[f"rel_{stat}"].iloc[0] - ref))
                tests.append((c, s_test, stat, ref, float(base.loc[s_test, stat].median())))
    thr_m = {s: K_SIGMA * robust_sd(v) for s, v in nulls.items()}
    for w in WIDTHS_M:
        for d in DELTAS:
            inj = cv[(cv.width_m == w) & (cv.delta == d)].set_index(["session", "cell"])
            for stat in ["S1", "S2"]:
                hits = [inj.loc[(s, c), stat] - smed - ref > thr_m[stat] for c, s, st, ref, smed in tests if st == stat]
                mrows.append(dict(stat=stat, width_m=w, delta=d, n_tests=len(hits), thr=round(thr_m[stat], 3),
                                  null_sd=round(thr_m[stat] / K_SIGMA, 3), detect=round(float(np.mean(hits)), 3)))
    Mdf = pd.DataFrame(mrows)
    Mdf.to_csv(out / "multinight_detection.csv", index=False)

    # 5) 같은 시험 셀·같은 정규화(세션 전체 셀 중앙값)·같은 경험 오탐률에서 기준선 3종 비교 (Codex 검토 2026-12-24 권고)
    #    nobase: 시험 밤 상대값 그대로 / pair: 시간상 가장 가까운 다른 밤 1회 / multi: 다른 밤들 상대값의 중앙값
    cmp_rows = []
    inj_idx = cv.set_index(["session", "cell", "width_m", "delta"])
    for stat in ["S1", "S2"]:
        recs5 = []
        for c in mcells:
            g = b0[b0.cell == c]
            nights = sorted(g.night.unique())
            for night in nights:
                gn = g[g.night == night]
                others = g[g.night != night]
                if others.night.nunique() < 2:
                    continue
                s_test = gn.session.iloc[0]
                smed = float(base.loc[s_test, stat].median())
                per_night = others.groupby("night")[f"rel_{stat}"].median()
                nearest = min(per_night.index, key=lambda n: abs(int(n) - int(night)))
                recs5.append(dict(cell=c, s=s_test, smed=smed, rel=float(gn[f"rel_{stat}"].iloc[0]),
                                  ref_pair=float(per_night[nearest]), ref_multi=float(per_night.median())))
        R5 = pd.DataFrame(recs5)
        for method, ref in [("nobase", 0.0), ("pair", "ref_pair"), ("multi", "ref_multi")]:
            r_ref = 0.0 if ref == 0.0 else R5[ref].values
            clean = R5.rel.values - r_ref
            for fp in (0.01, 0.025):
                thr = float(np.quantile(clean, 1 - fp))
                row = dict(stat=stat, method=method, fp_target=fp, n_tests=len(R5), thr=round(thr, 3),
                           clean_robust_sd=round(robust_sd(clean), 3), fp_obs=round(float(np.mean(clean > thr)), 3))
                for w in WIDTHS_M:
                    for d in DELTAS:
                        injv = np.array([inj_idx.loc[(r.s, r.cell, w, d), stat] for r in R5.itertuples()]) - R5.smed.values
                        row[f"{w:g}m_{d:g}C"] = round(float(np.mean(injv - r_ref > thr)), 3)
                cmp_rows.append(row)
    CMP = pd.DataFrame(cmp_rows)
    CMP.to_csv(out / "baseline_same_fp_compare.csv", index=False)

    summ = (P.groupby(["stat", "width_m", "delta"])
            .agg(n_pairs=("detect", "size"), detect_median=("detect", "median"), detect_mean=("detect", "mean"),
                 thr_median=("thr", "median"), null_fp=("null_fp", "mean")).round(3).reset_index())
    summ.to_csv(out / "pair_detection_summary.csv", index=False)
    cfg = dict(created="2026-12-24", seed=SEED, pairs=args.pairs, frame_stride=FRAME_STRIDE, min_frames=MIN_FRAMES,
               rows=ROWS, cols=COLS, px_per_m=round(PX_PER_M, 1), deltas=DELTAS, widths_m=WIDTHS_M, k_sigma=K_SIGMA,
               n_frames=int(len(meta)), n_multinight_cells=int(len(mcells)), runtime_s=round(time.time() - t0))
    (out / "inject_config.json").write_text(json.dumps(cfg, indent=1), encoding="utf-8")
    with pd.option_context("display.width", 200, "display.max_rows", 200):
        print("== pair baseline (median over night pairs)")
        print(summ.pivot_table(index=["stat", "width_m"], columns="delta", values="detect_median").to_string())
        print(summ.groupby("stat")[["thr_median", "null_fp"]].first())
        print(f"== multi-night baseline (cells >= 3 nights: {len(mcells)})")
        print(Mdf.pivot_table(index=["stat", "width_m"], columns="delta", values="detect").to_string())
        print(Mdf.groupby("stat")[["n_tests", "null_sd", "thr"]].first())
        print("== same cells / same normalization / same empirical FP")
        print(CMP[["stat", "method", "fp_target", "n_tests", "clean_robust_sd", "1m_1C", "1m_2C", "2m_2C", "2m_3C", "3m_3C", "3m_5C"]].to_string(index=False))
    print(f"done ({time.time() - t0:.0f}s) -> {out}")


if __name__ == "__main__":
    main()
