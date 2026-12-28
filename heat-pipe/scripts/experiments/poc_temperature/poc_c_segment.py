"""PoC 실험 C-seg: 25 m 구간 단위 노면 온도의 통과 간 재현성 (docs/POC_EXPERIMENT_C_DESIGN_20261224.md §7).

픽셀 정합(C0)이 안 되므로 구간 단위로 본다. 질문: 같은 구간의 "상대 노면 온도"가 다른 날 통과에서도 재현되는가.
재현 잔차가 작으면, 넓은 발열(배관 띠가 화면 아래 노면을 덮는 경우)은 구간 기준선으로 잡을 수 있다.

- 쌍·셀: poc_c_inventory.py repeat_pass_pairs.json (같은 방향 공유 25 m 셀)
- 프레임 통계: 화면 아래 노면 띠(행 200~287, 가운데 열 96~287)의 ℃ 중앙값(차량 영향을 줄이려 아래쪽만 사용).
  셀 안 이동 중 프레임을 FRAME_STRIDE 간격으로 읽고, 빈 프레임(raw 0) 제외
- 셀 값 = 셀 안 프레임 통계의 중앙값(프레임 ≥ MIN_FRAMES). 쌍마다 공통 셀의 중앙값을 빼서 상대값으로 만든다
  (날짜·시각에 따른 전체 수준 차이 제거)
- 지표: 쌍별 상대값 상관 r, 잔차(B − A) robust σ, 같은 통과 안 반분 신뢰도(짝수/홀수 프레임) σ
원본(E:\\heatpipe)은 읽기만 한다.

실행 (heat-pipe/ 에서):
  ../heat/Scripts/python.exe scripts/experiments/poc_temperature/poc_c_segment.py \
      --pairs results/poc_C_repeat_20261224/inventory/repeat_pass_pairs.json --out results/poc_C_repeat_20261224/segment_v1
"""
import argparse
import json
import math
import sys
import time
from collections import defaultdict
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
ROWS = (200, 288)
COLS = (96, 288)


def robust_sd(x):
    x = np.asarray(x, float)
    return float(1.4826 * np.median(np.abs(x - np.median(x)))) if len(x) else np.nan


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pairs", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    t0 = time.time()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=False)
    inv_cfg = json.loads((Path(args.pairs).parent / "inventory_config.json").read_text(encoding="utf-8"))
    lat0, lon0 = inv_cfg["origin"]
    pairs = json.loads(Path(args.pairs).read_text(encoding="utf-8"))

    tracks, need = {}, defaultdict(set)
    for p in pairs:
        for s in (p["a"], p["b"]):
            if s not in tracks:
                tracks[s] = load_track(s, lat0, lon0)
        ha, hb = cell_heading(tracks[p["a"]]), cell_heading(tracks[p["b"]])
        same = {c for c in set(ha) & set(hb) if angdiff(ha[c], hb[c]) < HEADING_TOL}
        p["cells"] = same
        need[p["a"]] |= same
        need[p["b"]] |= same

    # 세션 × 셀 프레임 통계 (세션당 한 번만 읽음)
    vals = []  # session, cell, frame, stat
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
                band = to_celsius(raw[ROWS[0]:ROWS[1], COLS[0]:COLS[1]])
                vals.append((s, c, i, float(np.median(band))))
        print(f"  {s}: cells {len(by_cell)} ({time.time() - t0:.0f}s)", flush=True)
    fv = pd.DataFrame(vals, columns=["session", "cell", "frame", "stat"])
    fv["cell"] = fv.cell.map(lambda c: f"{c[0]}_{c[1]}")
    fv.to_csv(out / "frame_stats.csv", index=False)

    def cell_table(df):
        g = df.groupby(["session", "cell"]).stat
        t = pd.DataFrame({"v": g.median(), "n": g.size()}).reset_index()
        return t[t.n >= MIN_FRAMES]

    ct = cell_table(fv)
    fv = fv.sort_values(["session", "cell", "frame"])
    fv["half"] = fv.groupby(["session", "cell"]).cumcount() % 2
    ct_h = {h: cell_table(fv[fv.half == h]) for h in (0, 1)}

    rows = []
    for p in pairs:
        cells = {f"{c[0]}_{c[1]}" for c in p["cells"]}
        a = ct[(ct.session == p["a"]) & ct.cell.isin(cells)].set_index("cell").v
        b = ct[(ct.session == p["b"]) & ct.cell.isin(cells)].set_index("cell").v
        common = a.index.intersection(b.index)
        if len(common) < 5:
            continue
        ra, rb = a[common] - a[common].median(), b[common] - b[common].median()
        resid = rb - ra
        # 같은 통과 반분(B 세션): 짝수/홀수 프레임 셀 값 차
        h0 = ct_h[0][(ct_h[0].session == p["b"])].set_index("cell").v
        h1 = ct_h[1][(ct_h[1].session == p["b"])].set_index("cell").v
        ch = h0.index.intersection(h1.index).intersection(common)
        rows.append(dict(tod=p["tod"], a=p["a"], b=p["b"], gap_h=p["gap_h"], n_cells=len(common),
                         spread_a=round(robust_sd(ra), 3), spread_b=round(robust_sd(rb), 3),
                         r=round(float(np.corrcoef(ra, rb)[0, 1]), 3), resid_sd=round(robust_sd(resid), 3),
                         split_half_sd=round(robust_sd((h0[ch] - h1[ch]).values), 3) if len(ch) >= 5 else np.nan,
                         abs_level_diff=round(float(b[common].median() - a[common].median()), 2)))
    res = pd.DataFrame(rows).sort_values(["tod", "n_cells"], ascending=[True, False])
    res.to_csv(out / "pair_reproducibility.csv", index=False)
    cfg = dict(created="2026-12-24", seed=SEED, pairs=args.pairs, frame_stride=FRAME_STRIDE, min_frames=MIN_FRAMES,
               rows=ROWS, cols=COLS, n_frames=len(fv), runtime_s=round(time.time() - t0))
    (out / "segment_config.json").write_text(json.dumps(cfg, indent=1), encoding="utf-8")
    with pd.option_context("display.width", 220):
        print(res.to_string(index=False))
        print(res.groupby("tod")[["r", "resid_sd", "split_half_sd", "spread_b"]].median().round(3))
    print(f"done ({time.time() - t0:.0f}s) -> {out}")


if __name__ == "__main__":
    main()
