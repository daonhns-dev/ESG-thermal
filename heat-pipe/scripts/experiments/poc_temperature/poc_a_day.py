"""PoC 과제: 낮 감점 시험 — 원근 보정 가는 구조 감점(pc)과 경계 날카로움 감점(sharp), 낮 독립 세트 (CPU).

배경: 가는 구조 감점(e4_half)은 낮에 효과가 없어 밤에만 쓴다(원근 때문에 낮 노면 발열 자체가 납작함).
수평선 추정(12/28)으로 원근 보정(pc)이 가능해졌고, 밤 경계 날카로움 감점(× 0.75)도 낮에서는 시험하지 않았다.

설계
- 세션: 낮(06~19시 시작), 영상 품질 통과(poc_q_quality), 수평선 신뢰도 통과(창 ≥ 10, IQR ≤ 45)
  - day_sel  : 8/12~8/14 (실험 A 평가 세션 제외) — 감점 방식 선택
  - day_conf : 8/15~8/17 — 확인 (카메라 자세도 다름: 수평선 29~51 vs 105~125)
  - ref_A_day: 실험 A 낮 평가 세션 140209·131222 (참고)
- 프레임: 세션마다 무작위 30장(빈 프레임·앞뒤 150장 제외, 간격 ≥ 60), seed 20261228
- 표적: 세션 수평선으로 실제 m 크기, 폭 0.5/1 m, ΔT 2/5/10℃, 모양 gauss·box, 프레임당 2곳
  - 위치: cut10 ROI 안 띠(행 max(158, y_h + 74) + 8 ~ 279) 무작위. 낮은 차량 위에도 들어간다(노면 판정 없음)
- ROI cut10, robust_zscore gaussian σ45, road 모드, 봉우리 = poc_a_topk.peaks
- 감점(모두 × 0.5, sharp만 × 0.75): none(현재 낮 운영), raw(e4_half 화면 좌표), pc(원근 보정 e4_half),
  sharp(≥ 0.15), pc+sharp
- 지표: top-1/top-3, 세션별 오탐 1개/프레임 임계값 탐지율(det1)
출력: results/poc_A_day_<날짜>/ (frames.csv, injections.csv, horizon_used.csv, peaks.csv.gz, summary*.csv, config.json)

실행 (heat-pipe/ 에서, E: 연결 필요):
  ../heat/Scripts/python.exe scripts/experiments/poc_temperature/poc_a_day.py --out results/poc_A_day_20261228
"""
import argparse
import json
import os
import sys
import time
from multiprocessing import Pool
from pathlib import Path

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PROJECT_ROOT))
from re_testbed.algorithms import score_map  # noqa: E402
import scripts.experiments.poc_temperature.poc_c_extract as X  # noqa: E402
from scripts.experiments.poc_temperature.poc_a_heldout_night import pick_frames, read_frame  # noqa: E402
from scripts.experiments.poc_temperature.poc_a_horizon_roi import D_MIN, F_PX, QC_MAX_IQR, QC_MIN_WINDOWS, roi_tops, row_at, shapes  # noqa: E402
from scripts.experiments.poc_temperature.poc_a_paint import box_field, features  # noqa: E402
from scripts.experiments.poc_temperature.poc_a_synthetic import CAM_HEIGHT_M, H, W, gaussian_field  # noqa: E402
from scripts.experiments.poc_temperature.poc_a_topk import peaks  # noqa: E402

SEED = 20261228
SIGMA = 45
ROI = os.environ.get("POC_ROI", "cut10")  # HFOV 25.3°에서는 cut20(≈ 기존 cut10 행)
DELTAS = (2.0, 5.0, 10.0)
WIDTHS = (0.5, 1.0)
SHAPES = ("gauss", "box")
N_SLOTS = 2
E_THR, LAM = 4.0, 0.5
S_THR, LAM_S = 0.15, 0.75
BUDGET = 1.0
REF = ("20260813_140209", "20260814_131222")
PENS = ("none", "raw", "pc", "sharp", "pc+sharp")
_G: dict = {}


def day_group(s: str) -> str | None:
    if s in REF:
        return "ref_A_day"
    if s.startswith("202608") and s[:8] <= "20260814":
        return "day_sel"
    if s.startswith("202608"):
        return "day_conf"
    return None


def _init(src: str):
    s = Path(src)
    _G["fr"] = pd.read_csv(s / "frames.csv").set_index("frame_id")
    _G["inj"] = pd.read_csv(s / "injections.csv")
    _G["yh"] = pd.read_csv(s / "horizon_used.csv").set_index("session").y_h.to_dict()


def _rows(c, mask, y0, yh, tag):
    z = score_map(c, algorithm="robust_zscore", bg_method="gaussian", bg_param=SIGMA)
    ys, xs, v = peaks(z)
    el = shapes(z, ys, xs, v, y0, yh)
    ft = features(c, z, ys, xs, v)
    inside = mask[ys, xs] if (mask is not None and len(ys)) else np.zeros(len(ys), bool)
    return [dict(tag, rank0=i, score=round(float(s), 3), inside=bool(n), el_raw=round(float(e[0]), 2),
                 el_pc=round(float(e[1]), 2), sharp=round(float(f[1]), 4), amp=round(float(f[0]), 3))
            for i, (s, n, e, f) in enumerate(zip(v, inside, el, ft))]


def _work(frame_id: int):
    fr = _G["fr"].loc[frame_id]
    yh = float(_G["yh"][fr.session])
    y0 = roi_tops(yh)[ROI]
    full = X.to_celsius(read_frame(X.raw_path(fr.session, ".att"), int(fr.frame_idx)).copy())
    rows = _rows(full[y0:], None, y0, yh, dict(frame_id=frame_id, shape="none", inj_id=-1, width_m=0.0, delta=0.0))
    for r in _G["inj"][_G["inj"].frame_id == frame_id].itertuples():
        for shp in SHAPES:
            fld = (gaussian_field if shp == "gauss" else box_field)(r.xc, r.yc, r.sigma_x, r.sigma_y)
            mask = (fld >= 0.5)[y0:]
            for d in DELTAS:
                img = (full + np.round(d * fld * 100.0) / 100.0).astype(np.float32)[y0:]
                rows += _rows(img, mask, y0, yh, dict(frame_id=frame_id, shape=shp, inj_id=r.inj_id,
                                                      width_m=r.width_m, delta=d))
    return rows


def penalized(R: pd.DataFrame, pen: str) -> pd.Series:
    s = R.score.copy()
    if pen in ("raw",):
        s = s.where(R.el_raw < E_THR, s * LAM)
    if pen in ("pc", "pc+sharp"):
        s = s.where(R.el_pc < E_THR, s * LAM)
    if pen in ("sharp", "pc+sharp"):
        s = s.where(~(R.sharp >= S_THR), s * LAM_S)
    return s


def evaluate(R: pd.DataFrame, frames: pd.DataFrame, pen: str) -> pd.DataFrame:
    R = R.assign(s=penalized(R, pen))
    nfr = frames.groupby("session").size()
    Rk = R[R.s >= 1.0]
    thr = {}
    for sess, g in Rk[Rk.inj_id < 0].groupby("session"):
        allv = np.sort(g.s.to_numpy())[::-1]
        k = int(BUDGET * nfr[sess])
        thr[sess] = allv[k] if k < len(allv) else 1.0
    key = ["shape", "inj_id", "width_m", "delta"]
    inj = Rk[Rk.inj_id >= 0].sort_values(key + ["s"], ascending=[True] * 4 + [False])
    inj = inj.assign(rank=inj.groupby(key).cumcount() + 1)
    first = inj[inj.inside].groupby(key).agg(first_rank=("rank", "min"), best=("s", "max"))
    M = R[R.inj_id >= 0][key + ["session", "group"]].drop_duplicates(key).join(first, on=key)
    M["first_rank"] = M.first_rank.fillna(0)
    M["det1"] = [b >= thr.get(s, np.inf) if b == b else False for b, s in zip(M.best, M.session)]
    M["top1"] = M.first_rank == 1
    M["top3"] = (M.first_rank >= 1) & (M.first_rank <= 3)
    return M


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--horizon", default="results/poc_H_horizon_20261228_v2/horizon_sessions.csv")
    ap.add_argument("--quality", default="results/poc_Q_quality_20261228/quality_flags.csv")
    ap.add_argument("--out", required=True)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--summary-only", action="store_true")
    args = ap.parse_args()
    t0 = time.time()
    out = Path(args.out)
    if args.summary_only:
        frames = pd.read_csv(out / "frames.csv")
        R = pd.read_csv(out / "peaks.csv.gz")
    else:
        out.mkdir(parents=True, exist_ok=False)
        hz = pd.read_csv(args.horizon).merge(pd.read_csv(args.quality)[["session", "quality_ok"]], on="session")
        hz["group"] = hz.session.map(day_group)
        use = hz[(hz.tod == "day") & hz.group.notna() & hz.quality_ok & (hz.n_windows >= QC_MIN_WINDOWS)
                 & (hz.y_iqr <= QC_MAX_IQR)]
        hz[hz.tod == "day"].to_csv(out / "sessions_considered.csv", index=False)
        rng = np.random.default_rng(SEED)
        fr, fid = [], 0
        for r in use.sort_values("session").itertuples():
            for i in pick_frames(r.session, rng):
                fr.append(dict(frame_id=fid, session=r.session, group=r.group, frame_idx=i))
                fid += 1
        frames = pd.DataFrame(fr)
        frames.to_csv(out / "frames.csv", index=False)
        yh = use.set_index("session").y_h.to_dict()
        inj, iid = [], 0
        for f in frames.itertuples():
            y_lo = max(158, row_at(yh[f.session], D_MIN)) + 8
            for _ in range(N_SLOTS):
                xc, yc = float(rng.uniform(16, W - 16)), float(rng.uniform(y_lo, H - 9))
                ppm_x = max(yc - yh[f.session], 1.0) / CAM_HEIGHT_M
                ppm_y = ppm_x * max(yc - yh[f.session], 1.0) / F_PX
                for w in WIDTHS:
                    inj.append(dict(inj_id=iid, frame_id=f.frame_id, xc=round(xc, 2), yc=round(yc, 2), width_m=w,
                                    sigma_x=round(max(w * ppm_x / 2.355, 1.0), 3),
                                    sigma_y=round(max(w * ppm_y / 2.355, 1.0), 3)))
                iid += 1
        pd.DataFrame(inj).to_csv(out / "injections.csv", index=False)
        use[["session", "y_h", "group"]].to_csv(out / "horizon_used.csv", index=False)
        print(f"sessions {use.groupby('group').session.apply(list).to_dict()}, frames {len(frames)}", flush=True)
        with Pool(args.workers, initializer=_init, initargs=(str(out),)) as pool:
            res = pool.map(_work, frames.frame_id.tolist(), chunksize=2)
        R = pd.DataFrame([r for a in res for r in a])
        R.to_csv(out / "peaks.csv.gz", index=False)
        cfg = dict(created="2026-12-28", seed=SEED, roi=ROI, f_px=F_PX, d_min=D_MIN, sigma=SIGMA, deltas=DELTAS, widths_m=WIDTHS,
                   shapes=SHAPES, n_slots=N_SLOTS, e_thr=E_THR, lam=LAM, s_thr=S_THR, lam_s=LAM_S, budget=BUDGET,
                   pens=PENS, ref=REF, select_on="day_sel", confirm_on=["day_conf", "ref_A_day"],
                   sharp_params_from="night (poc_a_paint, not re-tuned on day)", runtime_s=round(time.time() - t0))
        (out / "config.json").write_text(json.dumps(cfg, indent=1), encoding="utf-8")
        print(f"scored ({time.time() - t0:.0f}s)", flush=True)
    R = R.join(frames.set_index("frame_id")[["session", "group"]], on="frame_id")
    rows = []
    for pen in PENS:
        M = evaluate(R, frames, pen)
        for lvl, gk in (("group", ["group"]), ("session", ["group", "session"])):
            for kv, g in M.groupby(gk + ["shape", "width_m", "delta"]):
                rows.append(dict(zip(gk + ["shape", "width_m", "delta"], kv), level=lvl, pen=pen, n=len(g),
                                 top1=round(float(g.top1.mean()), 4), top3=round(float(g.top3.mean()), 4),
                                 det1=round(float(g.det1.mean()), 4)))
    S = pd.DataFrame(rows)
    S[S.level == "group"].drop(columns=["level", "session"]).to_csv(out / "summary.csv", index=False)
    S[S.level == "session"].drop(columns="level").to_csv(out / "summary_session.csv", index=False)
    g = S[S.level == "group"]
    with pd.option_context("display.width", 250, "display.max_rows", 400):
        for m in ("det1", "top1", "top3"):
            for grp in ("day_sel", "day_conf", "ref_A_day"):
                print(f"== {grp} {m}")
                print(g[g.group == grp].pivot_table(index="pen", columns=["shape", "width_m", "delta"], values=m,
                                                    sort=False).round(2).to_string())
    print(f"done ({time.time() - t0:.0f}s) -> {out}")


if __name__ == "__main__":
    main()
