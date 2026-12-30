"""PoC 과제: 차로 폭으로 카메라 장착 높이 H 확인 (CPU, 모델 없음).

배경: poc_f_scale은 H·f(≈ 1,540)만 정한다. HFOV는 H = 1.8 m 가정에서 25.3°다. H는 가로 축척으로 따로 잰다.
원리: 평평한 노면·roll 0·pitch 0 근사(pitch θ면 H가 1/cos θ배 크게 나옴, 이 데이터 ≤ 1.4%). 옆 거리 X(m)의 직선(차선)은 화면에서 소실점 (x_v, y_h)를 지나고
      기울기 s = dx/dy = X / H 이다(f와 무관). 내 차로 양쪽 차선 s_L < 0 < s_R 이면 차로 폭 L = H (s_R − s_L).
      → H = L / (s_R − s_L). 차로 폭은 도시부 3.0~3.5 m(가정, 기본 3.25 m)
방법
  1) 세션(영상 품질·수평선 신뢰도 통과)마다 고르게 N_FRAMES장, ℃ → 8bit → LSD 선분
  2) 선분 직선이 수평선 행에서 세션 소실점 x_v와 TOL px 안으로 지나고, 선분이 y_h + Y_GAP 아래에 있으면 차선 후보
  3) 기울기 s의 길이 가중 히스토그램(세션 합) → 양쪽 가장 센 봉우리 = 내 차로 경계
  4) 세션 sum_s = s_R − s_L, H(L) = L / sum_s. 점검용으로 대표 프레임에 두 직선을 그린 접촉 시트
출력: results/poc_F_height_<날짜>/ (height_sessions.csv, hist.npz, sheet_*.png, config.json)

실행 (heat-pipe/ 에서, E: 연결 필요):
  ../heat/Scripts/python.exe scripts/experiments/poc_temperature/poc_f_height.py --out results/poc_F_height_20261230
"""
import argparse
import json
import sys
import time
from multiprocessing import Pool
from pathlib import Path

import cv2
import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PROJECT_ROOT))
import scripts.experiments.poc_temperature.poc_c_extract as X  # noqa: E402
from scripts.experiments.poc_temperature.poc_a_heldout_night import read_frame  # noqa: E402
from scripts.experiments.poc_temperature.poc_h_horizon import to_u8  # noqa: E402

H, W = 288, 384
N_FRAMES = 120
EDGE_SKIP = 150
MIN_LEN = 15.0
TOL = 8.0  # px, 수평선 행에서 소실점과의 거리
Y_GAP = 20  # 수평선 바로 아래(먼 노면)는 뺀다
S_BINS = np.arange(-3.0, 3.0001, 0.02)
S_SIDE = (0.25, 2.5)  # 내 차로 경계 탐색 범위 |s|
LANE_M = (3.0, 3.25, 3.5)
HF = 1540.0
_G: dict = {}


def lane_slopes(img8: np.ndarray, xv: float, yh: float) -> tuple[np.ndarray, np.ndarray]:
    lsd = cv2.createLineSegmentDetector(cv2.LSD_REFINE_STD)
    ln = lsd.detect(cv2.GaussianBlur(img8, (3, 3), 0))[0]
    if ln is None:
        return np.zeros(0), np.zeros(0)
    s = ln.reshape(-1, 4).astype(np.float64)
    x0, y0, x1, y1 = s.T
    dy = y1 - y0
    L = np.hypot(x1 - x0, dy)
    ok = (L >= MIN_LEN) & (np.abs(dy) >= 5) & (np.minimum(y0, y1) >= yh + Y_GAP)
    sl = np.where(ok, (x1 - x0) / np.where(dy == 0, 1, dy), np.nan)
    x_at_h = x0 + (yh - y0) * sl
    ok &= np.abs(x_at_h - xv) <= TOL
    return sl[ok], L[ok]


def smooth_hist(sl, wt):
    h, _ = np.histogram(sl, bins=S_BINS, weights=wt)
    return cv2.GaussianBlur(h.astype(np.float32).reshape(1, -1), (0, 0), 2.0).ravel()


PK_MIN = 1.5  # 봉우리 / 탐색 범위 중앙값. 미만이면 차선 증거 없음으로 보고 H를 내지 않는다


def side_peak(h, centers, sign):
    m = (sign * centers >= S_SIDE[0]) & (sign * centers <= S_SIDE[1])
    if h[m].max() <= 0:
        return np.nan, 0.0
    i = np.argmax(np.where(m, h, -1))
    return float(centers[i]), float(h[i] / (np.median(h[m]) + 1e-9))


def run_session(row: dict) -> dict:
    sess, xv, yh = row["session"], float(row["vp_x"]), float(row["y_h"])
    p = X.raw_path(sess, ".att")
    n = (p.stat().st_size - 8) // (H * W * 2)
    lo, hi = (EDGE_SKIP, n - EDGE_SKIP) if n > 2 * EDGE_SKIP + 10 else (0, n - 1)
    sls, wts, rep, used = [], [], None, 0
    for i in np.unique(np.linspace(lo, hi, N_FRAMES).astype(int)):
        raw = read_frame(p, int(i))
        if X.is_blank(raw):
            continue
        img8 = to_u8(X.to_celsius(raw.copy()))
        s, L = lane_slopes(img8, xv, yh)
        sls.append(s)
        wts.append(np.minimum(L, 80.0))
        used += 1
        if rep is None and used == N_FRAMES // 2:
            rep = img8
    sl = np.concatenate(sls) if sls else np.zeros(0)
    wt = np.concatenate(wts) if wts else np.zeros(0)
    h = smooth_hist(sl, wt)
    c = (S_BINS[:-1] + S_BINS[1:]) / 2
    sL, pL = side_peak(h, c, -1)
    sR, pR = side_peak(h, c, +1)
    if not (pL >= PK_MIN and pR >= PK_MIN):
        sL = sR = np.nan  # 한쪽이라도 증거가 약하면 H 없음
    out = dict(session=sess, tod=row["tod"], y_h=yh, vp_x=xv, n_used=used, n_seg=len(sl), s_L=round(sL, 3), s_R=round(sR, 3),
               pk_L=round(pL, 1), pk_R=round(pR, 1), sum_s=round(sR - sL, 3), asym=round((sR + sL) / (sR - sL), 3))
    for Lm in LANE_M:
        out[f"H_{Lm:g}"] = round(Lm / (sR - sL), 3)
    return dict(row=out, hist=h, rep=rep)


def draw(r: dict, img8: np.ndarray) -> np.ndarray:
    v = cv2.cvtColor(img8 if img8 is not None else np.zeros((H, W), np.uint8), cv2.COLOR_GRAY2BGR)
    yh, xv = r["y_h"], r["vp_x"]
    for s, col in ((r["s_L"], (0, 255, 0)), (r["s_R"], (0, 0, 255))):
        if not np.isfinite(s):
            continue
        cv2.line(v, (int(round(xv)), int(round(yh))), (int(round(xv + s * (H - 1 - yh))), H - 1), col, 1)
    cv2.line(v, (0, int(round(yh))), (W - 1, int(round(yh))), (255, 200, 0), 1)
    cv2.putText(v, f"{r['session'][4:]} H3.25={r['H_3.25']:.2f}", (4, 14), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (0, 255, 255), 1)
    return v


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--flags", default="results/poc_session_flags_20261228/session_flags.csv")
    ap.add_argument("--horizon", default="results/poc_H_horizon_20261228_v2/horizon_sessions.csv")
    ap.add_argument("--out", required=True)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args()
    t0 = time.time()
    out = Path(a.out)
    fl = pd.read_csv(a.flags)
    hz = pd.read_csv(a.horizon)[["session", "vp_x"]]
    S = fl[~fl.quality_bad & ~fl.horizon_low_conf].merge(hz, on="session")
    if a.limit:
        S = S.head(a.limit)
    if S.empty:
        sys.exit("대상 세션 0개: --flags / --horizon 입력을 확인")
    out.mkdir(parents=True, exist_ok=False)
    with Pool(a.workers) as pool:
        res = pool.map(run_session, S[["session", "tod", "y_h", "vp_x"]].to_dict("records"), chunksize=1)
    D = pd.DataFrame([r["row"] for r in res])
    D.to_csv(out / "height_sessions.csv", index=False)
    np.savez_compressed(out / "hist.npz", hist=np.stack([r["hist"] for r in res]), sessions=D.session.to_numpy(),
                        bins=S_BINS)
    tiles = [draw(r["row"], r["rep"]) for r in res]
    for k in range(0, len(tiles), 12):
        t = tiles[k:k + 12] + [np.zeros_like(tiles[0])] * (12 - len(tiles[k:k + 12]))
        cv2.imwrite(str(out / f"sheet_{k // 12:02d}.png"), np.vstack([np.hstack(t[j:j + 4]) for j in range(0, 12, 4)]))
    cfg = dict(created=time.strftime("%Y-%m-%d"), flags=a.flags, horizon=a.horizon, n_frames=N_FRAMES, min_len=MIN_LEN,
               tol=TOL, y_gap=Y_GAP, s_side=S_SIDE, lane_m=LANE_M, seed="none (deterministic)", runtime_s=round(time.time() - t0))
    (out / "config.json").write_text(json.dumps(cfg, indent=1), encoding="utf-8")
    with pd.option_context("display.width", 220, "display.max_rows", 100):
        print(D.drop(columns=["vp_x"]).to_string(index=False))
        print(D.groupby("tod")[["sum_s", "H_3.25"]].median())
        print("median H_3.25", D["H_3.25"].median(), "IQR", D["H_3.25"].quantile([.25, .75]).tolist())
    print(f"done ({time.time() - t0:.0f}s) -> {out}")


if __name__ == "__main__":
    main()
