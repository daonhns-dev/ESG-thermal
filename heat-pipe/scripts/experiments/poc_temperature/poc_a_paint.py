"""PoC 과제: 노면 도색(횡단보도·문자·차선) 오탐 억제 — 모서리 날카로움 감점 (밤, CPU).

배경: 운영안 §5-3. 가는 구조 감점(e4_half)과 수평선 기준 ROI(cut10) 뒤에도 남는 밤 오탐 상당수가 넓은 노면 도색이다.
가설: 도색은 경계가 1~2 px 계단이고 안쪽이 평평하다. 묻힌 관에서 올라온 열은 흙을 지나며 퍼져 경계가 완만하다.
  주의: 합성 표적이 가우시안이라 "완만함"을 쓰면 순환 위험이 있다. 그래서 경계가 날카로운 상자 표적(box,
  물이 스며 나온 젖은 자국처럼 경계가 뚜렷한 발열 대용)을 같이 넣고, 감점이 이를 얼마나 잃는지 함께 잰다.

설계
- 프레임·표적 위치·수평선: results/poc_A_horizon_roi_20261228/ (frames.csv, injections.csv, horizon_used.csv) 그대로
- ROI: cut10 (위쪽 = max(158, y_h + 74)). 배경·MAD는 ROI 전체(road 모드), robust_zscore gaussian σ45
- 표적 모양: gauss(기존), box(같은 중심, 반지름 = 1.1774σ 타원 = 폭 width_m, 경계 Gσ1 px)
- 봉우리 특징 (ROI ℃ c, 점수 z):
  - el_raw : 길이/폭 비 (기존 감점용)
  - amp    : Gσ0.7(c) 봉우리 값 − 바깥 고리(영역 3~8 px 밖) 중앙값 (℃)
  - sharp  : 경계 띠(영역 ±2 px)의 |∇Gσ0.7(c)| p90 / amp  (1/px). 계단 경계는 크고, 완만한 열은 작다
  - plateau: 영역 안 z ≥ 0.8·봉우리 비율 (평평함)
- 감점: thin(e4_half) 뒤에 sharp ≥ S_THR이면 × λ (0.5, 0.75). S_THR 선택은 aug_night·gauss, 확인은 tb_night·ref_A와 box
- 육안 확인용: 프레임마다 thin 감점 후 비주입 1위 봉우리의 64×64 ℃ 조각 (crops_top1.npz)
출력: results/poc_A_paint_<날짜>/ (peaks.csv.gz, crops_top1.npz, summary.csv, summary_session.csv, config.json)

실행 (heat-pipe/ 에서, E: 연결 필요):
  ../heat/Scripts/python.exe scripts/experiments/poc_temperature/poc_a_paint.py --out results/poc_A_paint_20261228
"""
import argparse
import json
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
from scripts.experiments.poc_temperature.poc_a_horizon_roi import roi_tops, shapes  # noqa: E402
from scripts.experiments.poc_temperature.poc_a_synthetic import H, W, gaussian_field  # noqa: E402
from scripts.experiments.poc_temperature.poc_a_thin_penalty import FLOOR, HALF  # noqa: E402
from scripts.experiments.poc_temperature.poc_a_topk import peaks  # noqa: E402

SIGMA = 45
ROI = os.environ.get("POC_ROI", "cut10")  # 보정 기하(POC_HFOV_DEG=25.3) 재확인은 cut15
THIN = os.environ.get("POC_THIN", "raw")  # raw | pc (원근 보정 가는 구조 감점)
EL = "el_raw" if THIN == "raw" else "el_pc"
DELTAS = (2.0, 5.0)
SHAPES = ("gauss", "box")
E_THR, LAM = 4.0, 0.5
BUDGET = 1.0
S_GRID = (0.08, 0.10, 0.12, 0.15, 0.20, 0.25, 0.30, 0.40)
SHARP_LAMS = (0.5, 0.75)  # 0.75는 0.5 결과(확인 세트 포함)를 본 뒤 추가한 값
CROP = 32  # 반쪽 크기
_G: dict = {}


def box_field(xc, yc, sx, sy) -> np.ndarray:
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    a, b = max(1.1774 * sx, 1.0), max(1.1774 * sy, 1.0)
    m = ((((xx - xc) / a) ** 2 + ((yy - yc) / b) ** 2) <= 1.0).astype(np.float32)
    return cv2.GaussianBlur(m, (0, 0), 1.0)


def features(c: np.ndarray, z: np.ndarray, ys, xs, v) -> np.ndarray:
    """봉우리마다 (amp, sharp, plateau, area)."""
    cs = cv2.GaussianBlur(c, (0, 0), 0.7)
    g = np.hypot(cv2.Sobel(cs, cv2.CV_32F, 1, 0), cv2.Sobel(cs, cv2.CV_32F, 0, 1)) / 8.0
    out = np.full((len(v), 4), np.nan, np.float32)
    cache = {}
    k3 = np.ones((3, 3), np.uint8)
    for i, (y, x, p) in enumerate(zip(ys, xs, v)):
        t = round(max(HALF * float(p), FLOOR), 2)
        if t not in cache:
            cache[t] = cv2.connectedComponents((z >= t).astype(np.uint8), connectivity=8)[1]
        reg = (cache[t] == cache[t][y, x]).astype(np.uint8)
        area = int(reg.sum())
        if area < 3:
            continue
        d2, e2 = cv2.dilate(reg, k3, iterations=2), cv2.erode(reg, k3, iterations=2)
        d3, d8 = cv2.dilate(reg, k3, iterations=3), cv2.dilate(reg, k3, iterations=8)
        ring = (d8 > 0) & (d3 == 0)
        band = (d2 > 0) & (e2 == 0)
        if ring.sum() < 5 or band.sum() < 3:
            continue
        amp = float(cs[y, x] - np.median(cs[ring]))
        out[i] = (amp, float(np.percentile(g[band], 90)) / max(amp, 0.05),
                  float((z[reg > 0] >= 0.8 * p).mean()), area)
    return out


def _init(src: str):
    s = Path(src)
    _G["fr"] = pd.read_csv(s / "frames.csv").set_index("frame_id")
    _G["inj"] = pd.read_csv(s / "injections.csv")
    _G["yh"] = pd.read_csv(s / "horizon_used.csv").set_index("session").y_h.to_dict()


def _rows(c, mask, tag, y0=0, yh=0.0):
    z = score_map(c, algorithm="robust_zscore", bg_method="gaussian", bg_param=SIGMA)
    ys, xs, v = peaks(z)
    el2 = shapes(z, ys, xs, v, y0, yh)
    ft = features(c, z, ys, xs, v)
    inside = mask[ys, xs] if (mask is not None and len(ys)) else np.zeros(len(ys), bool)
    rows = [dict(tag, rank0=i, y=int(yy), x=int(xx), score=round(float(s), 3), inside=bool(n), el_raw=round(float(e[0]), 2), el_pc=round(float(e[1]), 2),
                 amp=round(float(f[0]), 3), sharp=round(float(f[1]), 4), plateau=round(float(f[2]), 3), area=f[3])
            for i, (yy, xx, s, n, e, f) in enumerate(zip(ys, xs, v, inside, el2, ft))]
    return rows


def _work(frame_id: int):
    fr = _G["fr"].loc[frame_id]
    yh = float(_G["yh"][fr.session])
    y0 = roi_tops(yh)[ROI]
    full = X.to_celsius(read_frame(X.raw_path(fr.session, ".att"), int(fr.frame_idx)).copy())
    base = dict(frame_id=frame_id, y0=y0)
    rows = _rows(full[y0:], None, dict(base, shape="none", inj_id=-1, width_m=0.0, delta=0.0), y0, yh)
    # 육안 확인용: thin 감점 후 1위 비주입 봉우리 조각
    crop, top = np.zeros((2 * CROP, 2 * CROP), np.float32), None
    if rows:
        s = [r["score"] * (LAM if r[EL] >= E_THR else 1.0) for r in rows]
        top = rows[int(np.argmax(s))]
        pad = np.pad(full, CROP, mode="edge")
        yy, xx = top["y"] + y0 + CROP, top["x"] + CROP
        crop = pad[yy - CROP:yy + CROP, xx - CROP:xx + CROP].copy()
    for r in _G["inj"][_G["inj"].frame_id == frame_id].itertuples():
        for shp in SHAPES:
            fld = (gaussian_field if shp == "gauss" else box_field)(r.xc, r.yc, r.sigma_x, r.sigma_y)
            mask = (fld >= 0.5)[y0:]
            for d in DELTAS:
                img = (full + np.round(d * fld * 100.0) / 100.0).astype(np.float32)[y0:]
                rows += _rows(img, mask, dict(base, shape=shp, inj_id=r.inj_id, width_m=r.width_m, delta=d), y0, yh)
    return rows, crop, (None if top is None else dict(frame_id=frame_id, **{k: top[k] for k in
                                                                         ("y", "x", "score", "el_raw", "el_pc", "sharp", "amp", "plateau")}))


def penalize(R: pd.DataFrame, s_thr: float | None, lam2: float = LAM) -> pd.Series:
    s = R.score.where(R[EL] < E_THR, R.score * LAM)
    if s_thr is not None:
        s = s.where(~(R.sharp >= s_thr), s * lam2)
    return s


def evaluate(R: pd.DataFrame, frames: pd.DataFrame, s_thr: float | None, lam2: float = LAM) -> pd.DataFrame:
    R = R.assign(s=penalize(R, s_thr, lam2))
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
    ap.add_argument("--src", default="results/poc_A_horizon_roi_20261228")
    ap.add_argument("--out", required=True)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--summary-only", action="store_true")
    args = ap.parse_args()
    t0 = time.time()
    out, src = Path(args.out), Path(args.src)
    frames = pd.read_csv(src / "frames.csv")
    if args.summary_only:
        cfg0 = json.loads((out / "config.json").read_text(encoding="utf-8"))
        if cfg0.get("thin", "raw") != THIN or cfg0.get("roi") != ROI:
            sys.exit(f"설정 불일치: 저장 thin={cfg0.get('thin', 'raw')} roi={cfg0.get('roi')}, 현재 thin={THIN} roi={ROI}")
        if Path(cfg0.get("src", "")).resolve() != src.resolve():
            sys.exit(f"--src 불일치: 저장 src={cfg0.get('src')}, 현재 {src}")
        R = pd.read_csv(out / "peaks.csv.gz")
        if EL not in R.columns:
            sys.exit(f"{EL} 컬럼 없음: 이 결과는 {EL} 이전 실행이다")
    else:
        out.mkdir(parents=True, exist_ok=False)
        with Pool(args.workers, initializer=_init, initargs=(str(src),)) as pool:
            res = pool.map(_work, frames.frame_id.tolist(), chunksize=2)
        R = pd.DataFrame([r for a, _, _ in res for r in a])
        R.to_csv(out / "peaks.csv.gz", index=False)
        tops = pd.DataFrame([t for _, _, t in res if t is not None])
        np.savez_compressed(out / "crops_top1.npz", crops=np.stack([c for _, c, _ in res]),
                            frame_id=frames.frame_id.to_numpy())
        tops.to_csv(out / "top1_clean.csv", index=False)
        print(f"scored ({time.time() - t0:.0f}s)", flush=True)
    R = R.join(frames.set_index("frame_id")[["session", "group"]], on="frame_id")
    rows = []
    for lam2, s_thr in [(LAM, None)] + [(l, t) for l in SHARP_LAMS for t in S_GRID]:
        M = evaluate(R, frames, s_thr, lam2)
        for lvl, gk in (("group", ["group"]), ("session", ["group", "session"])):
            for kv, g in M.groupby(gk + ["shape", "width_m", "delta"]):
                rows.append(dict(zip(gk + ["shape", "width_m", "delta"], kv), level=lvl, lam2=lam2,
                                 s_thr=("off" if s_thr is None else s_thr), n=len(g),
                                 top1=round(float(g.top1.mean()), 4), top3=round(float(g.top3.mean()), 4),
                                 det1=round(float(g.det1.mean()), 4)))
    S = pd.DataFrame(rows)
    S[S.level == "group"].drop(columns=["level", "session"]).to_csv(out / "summary.csv", index=False)
    S[S.level == "session"].drop(columns="level").to_csv(out / "summary_session.csv", index=False)
    if not args.summary_only:
        cfg = dict(created=time.strftime("%Y-%m-%d"), src=str(src), roi=ROI, thin=THIN, hfov_deg=os.environ.get("POC_HFOV_DEG", "50.0"), sigma=SIGMA, deltas=DELTAS, shapes=SHAPES,
                   e_thr=E_THR, lam=LAM, budget=BUDGET, s_grid=S_GRID, sharp_lams=SHARP_LAMS, seed="targets from src (seed 20261228)",
                   select_on="aug_night gauss", confirm_on=["tb_night", "ref_A", "box"],
                   runtime_s=round(time.time() - t0))
        (out / "config.json").write_text(json.dumps(cfg, indent=1), encoding="utf-8")
    g = S[S.level == "group"]
    with pd.option_context("display.width", 250, "display.max_rows", 400):
        for grp in ["aug_night", "tb_night", "ref_A"]:
            print(f"== {grp} det1")
            print(g[g.group == grp].pivot_table(index=["lam2", "s_thr"], columns=["shape", "width_m", "delta"],
                                                values="det1", sort=False).round(2).to_string())
    print(f"done ({time.time() - t0:.0f}s) -> {out}")


if __name__ == "__main__":
    main()
