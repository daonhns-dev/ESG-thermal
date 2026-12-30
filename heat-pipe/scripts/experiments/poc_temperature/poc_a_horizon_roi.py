"""PoC 실험 A 보완: 세션별 수평선으로 노면 ROI 위쪽을 거리로 자르고, 표적 크기·가는 구조 감점을 원근 보정 (밤, CPU).

배경: 고정 ROI(행 158~287)가 덮는 노면 거리가 수평선에 따라 3~6 m(수평선 40) ~ 5~32 m(수평선 135)로 다르다.
수평선이 낮은(카메라가 위를 보는) 세션은 먼 노면 도색이 ROI 위쪽에 압축돼 들어와 오탐이 된다(10/29).
수평선: results/poc_H_horizon_20261228_v2/horizon_sessions.csv (poc_h_horizon.py, 직선 소실점 투표)

설계
- 프레임: 밤 독립 검증(results/poc_A_heldout_night_20261224/frames.csv)과 같은 프레임. 수평선 신뢰도가 낮은 세션은 제외
- 표적: 세션 수평선으로 실제 m 크기(가로 px/m = (y − y_h)/H_CAM, 세로 = 가로 × (y − y_h)/f). 폭 0.5/1 m, ΔT 2/5℃
  - 위치: 모든 ROI 변형에 공통으로 들어가는 띠(행 max(158, row(D_MIN)) + 8 ~ 279)에서 무작위 2곳. 그래서 변형 간 표적이 같다
- ROI 변형: fixed(158~287), cutD(위쪽 = max(158, row(D)) , D = 10/15/20 m). 배경·MAD는 ROI 전체(road 모드)
- 가는 구조 감점(e4_half: 길이/폭 비 ≥ 4이면 × 0.5) 두 가지
  - raw: 화면 좌표 그대로(현재 운영안)
  - pc: 원근 보정. 봉우리 행의 예상 납작함 f/(y − y_h)만큼 세로 좌표를 늘린 뒤 길이/폭 비 계산
- 선택/확인 분리: D·감점 방식 선택은 aug_night, 확인은 tb_night·ref_A
- 지표: top-1/top-3, 세션 자체 비주입 프레임으로 정한 오탐 1개/프레임 임계값에서의 탐지율
가정: 장착 높이 1.8 m, HFOV 50°(f ≈ 412 px), roll 0. 카메라 사양이 오면 거리값이 바뀐다.
출력: results/poc_A_horizon_roi_<날짜>/ (sessions_used.csv, injections.csv, peaks_raw.csv.gz, summary.csv, summary_session.csv, config.json)

실행 (heat-pipe/ 에서, E: 연결 필요):
  ../heat/Scripts/python.exe scripts/experiments/poc_temperature/poc_a_horizon_roi.py \
      --horizon results/poc_H_horizon_20261228_v2/horizon_sessions.csv --out results/poc_A_horizon_roi_20261228
"""
import argparse
import json
import math
import os
import sys
import time
from multiprocessing import Pool
from pathlib import Path

import cv2
import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PROJECT_ROOT))
from re_testbed.algorithms import score_map  # noqa: E402
import scripts.experiments.poc_temperature.poc_c_extract as X  # noqa: E402
from scripts.experiments.poc_temperature.poc_a_heldout_night import read_frame  # noqa: E402
from scripts.experiments.poc_temperature.poc_a_synthetic import CAM_HEIGHT_M, H, HFOV_DEG, W, gaussian_field  # noqa: E402
from scripts.experiments.poc_temperature.poc_a_thin_penalty import FLOOR, HALF  # noqa: E402
from scripts.experiments.poc_temperature.poc_a_topk import peaks  # noqa: E402

SEED = 20261228
SIGMA = 45
F_PX = (W / 2) / math.tan(math.radians(HFOV_DEG / 2))
ROI_FIXED_TOP = 158  # default_analysis_roi(top_frac=0.55)
D_CUTS = tuple(float(v) for v in os.environ.get("POC_D_CUTS", "10,15,20").split(","))  # HFOV를 바꾸면 거리도 바꾼다
D_MIN = min(D_CUTS)
DELTAS = (2.0, 5.0)
WIDTHS = (0.5, 1.0)
N_SLOTS = 2
E_THR, LAM = 4.0, 0.5
BUDGET = 1.0
QC_MIN_WINDOWS, QC_MAX_IQR = 10, 45.0  # poc_h_horizon v2: 창별 y 사분위 범위
_G: dict = {}


def row_at(yh: float, d_m: float) -> int:
    """평평한 노면에서 거리 d_m(m)가 보이는 행."""
    return int(math.ceil(yh + CAM_HEIGHT_M * F_PX / d_m))


def roi_tops(yh: float) -> dict[str, int]:
    tops = {"fixed": ROI_FIXED_TOP}
    for d in D_CUTS:
        tops[f"cut{d:g}"] = min(max(ROI_FIXED_TOP, row_at(yh, d)), H - 40)
    return tops


def shapes(z: np.ndarray, ys, xs, v, y_off: int, yh: float) -> np.ndarray:
    """봉우리마다 (elong_raw, elong_pc). pc는 봉우리 행의 예상 납작함 f/(y − y_h)로 세로를 늘린 값."""
    out = np.ones((len(v), 2), np.float32)
    cache = {}
    for i, (y, x, p) in enumerate(zip(ys, xs, v)):
        t = round(max(HALF * float(p), FLOOR), 2)
        if t not in cache:
            cache[t] = cv2.connectedComponents((z >= t).astype(np.uint8), connectivity=8)[1]
        lab = cache[t]
        yy, xx = np.nonzero(lab == lab[y, x])
        if len(yy) < 3:
            continue
        stretch = F_PX / max(y + y_off - yh, 1.0)
        for j, s in enumerate((1.0, stretch)):
            ev = np.linalg.eigvalsh(np.cov(np.vstack([xx, yy * s]).astype(np.float64)))
            lo, hi = max(ev[0], 0.25), max(ev[1], 0.25)
            out[i, j] = np.sqrt(hi / lo)
    return out


def _init(frames_csv: str, inj_csv: str, hz_csv: str):
    _G["fr"] = pd.read_csv(frames_csv).set_index("frame_id")
    _G["inj"] = pd.read_csv(inj_csv)
    _G["yh"] = pd.read_csv(hz_csv).set_index("session").y_h.to_dict()


def _rows(z, mask, y0, yh, tag):
    ys, xs, v = peaks(z)
    sh = shapes(z, ys, xs, v, y0, yh)
    inside = mask[ys, xs] if (mask is not None and len(ys)) else np.zeros(len(ys), bool)
    return [dict(tag, rank0=i, score=round(float(s), 3), inside=bool(n), el_raw=round(float(a), 2),
                 el_pc=round(float(b), 2)) for i, (s, n, (a, b)) in enumerate(zip(v, inside, sh))]


def _work(frame_id: int):
    fr = _G["fr"].loc[frame_id]
    yh = float(_G["yh"][fr.session])
    full = X.to_celsius(read_frame(X.raw_path(fr.session, ".att"), int(fr.frame_idx)).copy())
    kw = dict(algorithm="robust_zscore", bg_method="gaussian", bg_param=SIGMA)
    inj = _G["inj"][_G["inj"].frame_id == frame_id]
    fields = {(r.inj_id, r.width_m): gaussian_field(r.xc, r.yc, r.sigma_x, r.sigma_y) for r in inj.itertuples()}
    rows = []
    for roi, y0 in roi_tops(yh).items():
        rows += _rows(score_map(full[y0:], **kw), None, y0, yh,
                      dict(frame_id=frame_id, roi=roi, inj_id=-1, width_m=0.0, delta=0.0))
        for r in inj.itertuples():
            field = fields[(r.inj_id, r.width_m)]  # inj_id는 위치 단위(두 폭이 공유)
            mask = (field >= 0.5)[y0:]
            for d in DELTAS:
                img = (full + np.round(d * field * 100.0) / 100.0).astype(np.float32)[y0:]
                rows += _rows(score_map(img, **kw), mask, y0, yh,
                              dict(frame_id=frame_id, roi=roi, inj_id=r.inj_id, width_m=r.width_m, delta=d))
    return rows


def penalized(R: pd.DataFrame, pen: str) -> pd.Series:
    if pen == "none":
        return R.score
    el = R.el_raw if pen == "raw" else R.el_pc
    return R.score.where(el < E_THR, R.score * LAM)


def summarize(R: pd.DataFrame, frames: pd.DataFrame, out: Path):
    R = R.join(frames.set_index("frame_id")[["session", "group"]], on="frame_id")
    nfr = frames.groupby("session").size()
    rows = []
    key = ["inj_id", "width_m", "delta"]
    for roi in R.roi.unique():
        Rr = R[R.roi == roi]
        for pen in ("none", "raw", "pc"):
            Rr = Rr.assign(s=penalized(Rr, pen))
            Rk = Rr[Rr.s >= 1.0]
            cl = Rk[Rk.inj_id < 0]
            thr = {}
            for sess, g in cl.groupby("session"):
                allv = np.sort(g.s.to_numpy())[::-1]
                k = int(BUDGET * nfr[sess])
                thr[sess] = allv[k] if k < len(allv) else 1.0
            inj = Rk[Rk.inj_id >= 0].sort_values(key + ["s"], ascending=[True, True, True, False])
            inj = inj.assign(rank=inj.groupby(key).cumcount() + 1)
            first = inj[inj.inside].groupby(key).agg(first_rank=("rank", "min"), best=("s", "max"))
            M = Rr[Rr.inj_id >= 0][key + ["session", "group"]].drop_duplicates(key).join(first, on=key)
            M["first_rank"] = M.first_rank.fillna(0)
            M["det1"] = [b >= thr.get(s, np.inf) if b == b else False for b, s in zip(M.best, M.session)]
            for lvl, gk in (("group", ["group"]), ("session", ["group", "session"])):
                for kv, g in M.groupby(gk + ["width_m", "delta"]):
                    rows.append(dict(zip(gk + ["width_m", "delta"], kv), level=lvl, roi=roi, pen=pen, n=len(g),
                                     top1=round(float((g.first_rank == 1).mean()), 4),
                                     top3=round(float(((g.first_rank >= 1) & (g.first_rank <= 3)).mean()), 4),
                                     det1=round(float(g.det1.mean()), 4)))
    S = pd.DataFrame(rows)
    S[S.level == "group"].drop(columns=["level", "session"]).to_csv(out / "summary.csv", index=False)
    S[S.level == "session"].drop(columns="level").to_csv(out / "summary_session.csv", index=False)
    return S


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default="results/poc_A_heldout_night_20261224")
    ap.add_argument("--horizon", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--summary-only", action="store_true")
    args = ap.parse_args()
    t0 = time.time()
    out = Path(args.out)
    if args.summary_only:
        frames = pd.read_csv(out / "frames.csv")
        R = pd.read_csv(out / "peaks_raw.csv.gz")
    else:
        out.mkdir(parents=True, exist_ok=False)
        hz = pd.read_csv(args.horizon)
        hz["qc_use"] = (hz.n_windows >= QC_MIN_WINDOWS) & (hz.y_iqr <= QC_MAX_IQR)
        frames = pd.read_csv(Path(args.src) / "frames.csv")
        used = hz[hz.session.isin(frames.session) & hz.qc_use]
        hz[hz.session.isin(frames.session)].to_csv(out / "sessions_used.csv", index=False)
        dropped = sorted(set(frames.session) - set(used.session))
        frames = frames[frames.session.isin(used.session)].reset_index(drop=True)
        frames.to_csv(out / "frames.csv", index=False)
        print(f"sessions used {used.session.nunique()}, dropped (qc) {dropped}", flush=True)
        yh = used.set_index("session").y_h.to_dict()
        rng = np.random.default_rng(SEED)
        inj, iid = [], 0
        for fr in frames.itertuples():
            y_lo = max(ROI_FIXED_TOP, row_at(yh[fr.session], D_MIN)) + 8
            for _ in range(N_SLOTS):
                xc, yc = float(rng.uniform(16, W - 16)), float(rng.uniform(y_lo, H - 9))
                ppm_x = max(yc - yh[fr.session], 1.0) / CAM_HEIGHT_M
                ppm_y = ppm_x * max(yc - yh[fr.session], 1.0) / F_PX
                for w in WIDTHS:
                    inj.append(dict(inj_id=iid, frame_id=fr.frame_id, xc=round(xc, 2), yc=round(yc, 2), width_m=w,
                                    sigma_x=round(max(w * ppm_x / 2.355, 1.0), 3),
                                    sigma_y=round(max(w * ppm_y / 2.355, 1.0), 3)))
                iid += 1
        pd.DataFrame(inj).to_csv(out / "injections.csv", index=False)
        hz_path = out / "horizon_used.csv"
        used[["session", "y_h"]].to_csv(hz_path, index=False)
        with Pool(args.workers, initializer=_init,
                  initargs=(str(out / "frames.csv"), str(out / "injections.csv"), str(hz_path))) as pool:
            res = pool.map(_work, frames.frame_id.tolist(), chunksize=2)
        R = pd.DataFrame([r for a in res for r in a])
        R.to_csv(out / "peaks_raw.csv.gz", index=False)
        cfg = dict(created=time.strftime("%Y-%m-%d"), seed=SEED, src=args.src, horizon=args.horizon, sigma=SIGMA, f_px=F_PX,
                   cam_height_m=CAM_HEIGHT_M, roi_fixed_top=ROI_FIXED_TOP, d_cuts=D_CUTS, deltas=DELTAS,
                   widths_m=WIDTHS, n_slots=N_SLOTS, e_thr=E_THR, lam=LAM, budget=BUDGET,
                   qc=dict(min_windows=QC_MIN_WINDOWS, max_iqr=QC_MAX_IQR), dropped_sessions=dropped,
                   groups=sorted(frames.group.unique().tolist()), select_on="aug_night", confirm_on=["tb_night", "ref_A"], runtime_s=round(time.time() - t0))
        (out / "config.json").write_text(json.dumps(cfg, indent=1), encoding="utf-8")
        print(f"scored ({time.time() - t0:.0f}s)", flush=True)
    S = summarize(R, frames, out)
    with pd.option_context("display.width", 250, "display.max_rows", 400):
        g = S[(S.level == "group")]
        for grp in sorted(g.group.unique()):
            print(f"== {grp}")
            print(g[g.group == grp].pivot_table(index=["roi", "pen"], columns=["width_m", "delta"],
                                                values=["top1", "top3", "det1"]).round(2).to_string())
    print(f"done ({time.time() - t0:.0f}s) -> {out}")


if __name__ == "__main__":
    main()
