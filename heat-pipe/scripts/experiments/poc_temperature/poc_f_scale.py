"""PoC 과제: 영상 이동량 vs GPS로 노면 축척(H·f) 추정 — 화각 확인 (CPU, 모델 없음).

배경: 평평한 노면 핀홀에서 행 y의 거리 Z = H·f / (y − y_h). 거리 관련 값(10 m 자르기 = y_h + H·f/10,
표적 세로 크기 = (y − y_h)² / (H·f))은 모두 H·f에만 의존한다. 가로 축척 (y − y_h)/H는 H에만 의존한다.
지금 가정은 H = 1.8 m, HFOV 50°(f = 411.7 px) → H·f = 741. 12/23에 영상 이동량이 GPS보다 작아 HFOV ≈ 30°
가능성이 나왔지만, 세션별 비율이 2.06/1.90/1.20으로 일관되지 않았다. 그때는 수평선을 고정값(40·110)으로 썼다.
여기서는 세션별 수평선(poc_h_horizon v2)을 쓴다.

방법
1) .atg 프레임별 GPS에서 위치가 바뀌는 프레임(약 1 Hz 갱신)을 찾는다
2) 창 = 갱신 프레임 u_k ~ u_{k+M}(M = 5 갱신, 약 5 s). GPS 직선거리 D_gps. 조건: 속도 3~20 m/s,
   경로 직진도(직선거리/경로 길이) ≥ 0.98
3) 창 안 연속 프레임 쌍마다 LK 광류(앞뒤 검사 < 1 px)로 노면 점(행 max(y_h + 40, 150) ~ H − 8)을 추적하고,
   점마다 전진량 dz = HF0·(1/(y0 − y_h) − 1/(y1 − y_h)), 쌍의 값 = 중앙값(점 ≥ MIN_PTS). 합 = D_img(HF0 기준)
4) 창의 H·f = HF0 · D_gps / D_img. 세션 값 = 창별 중앙값, 신뢰도 = IQR
점검: up_lo = 위쪽 절반 행 점과 아래쪽 절반 행 점의 dz 중앙값 비(수평선·평평한 노면이 맞으면 1),
      dt_ts = 창 시작·끝 프레임 타임스탬프 차(초, 1 s 해상도. 갱신 5회면 약 5)
가정: roll 0, 평평한 노면, 노면 점이 대부분(앞차 등 함께 움직이는 점은 dz를 작게 만들어 H·f를 크게 만든다)
출력: results/poc_F_scale_<날짜>/ (scale_sessions.csv, scale_windows.csv, config.json)

실행 (heat-pipe/ 에서, E: 연결 필요):
  ../heat/Scripts/python.exe scripts/experiments/poc_temperature/poc_f_scale.py --out results/poc_F_scale_20261228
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
from datasets.att_atg_io import read_atg  # noqa: E402
import scripts.experiments.poc_temperature.poc_c_extract as X  # noqa: E402
from scripts.experiments.poc_temperature.poc_h_horizon import read_frame  # noqa: E402

H, W = 288, 384
FRAME_BYTES = H * W * 2
HF0 = 1.8 * (W / 2) / math.tan(math.radians(25.0))  # 741.1
M_UPD = 5
N_WIN = 15
V_MIN, V_MAX = 3.0, 20.0
STRAIGHT_MIN = 0.98
MIN_PTS = 15
EDGE_SKIP = 150
FPN = os.environ.get("POC_FPN", "0") == "1"  # 12/30: 고정 패턴(센서 무늬) 빼기. 저대비 세션에서 안 움직이는 무늬를 추적하는 문제 대응
FPN_N, FPN_SIG = 60, 15.0  # 12/30 시험 결과 대조 세션까지 나빠져 쓰지 않음
MIN_DY = float(os.environ.get("POC_MIN_DY", "0"))  # 12/30: 거의 안 움직인 점(저대비 노면에서 LK 실패) 제외, px. 0이면 기존과 같음
LK = dict(winSize=(21, 21), maxLevel=4, criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 30, 0.01))


def gps_track(session: str):
    recs = read_atg(X.raw_path(session, ".atg"))
    p = X.raw_path(session, ".att")
    n = min(len(recs), (p.stat().st_size - 8) // FRAME_BYTES)
    la = np.array([r.lat for r in recs[:n]])
    lo = np.array([r.lon for r in recs[:n]])
    ok = (np.abs(la) > 1) & (np.abs(lo) > 1)
    lat0 = float(np.median(la[ok])) if ok.any() else 0.0
    x = (lo - np.median(lo[ok]) if ok.any() else lo) * 111320 * math.cos(math.radians(lat0))
    y = (la - lat0) * 110540
    chg = np.nonzero((np.diff(la) != 0) | (np.diff(lo) != 0))[0] + 1
    chg = chg[ok[chg] & (chg >= EDGE_SKIP) & (chg < n - EDGE_SKIP)]
    ts = np.array([int(r.timestamp[11:13]) * 3600 + int(r.timestamp[14:16]) * 60 + int(r.timestamp[17:19]) for r in recs[:n]])
    return p, n, x, y, chg, ts


def to_u8_pair(a, b):
    lo, hi = np.percentile(np.concatenate([a.ravel(), b.ravel()]), [1, 99])
    f = lambda c: np.clip((c - lo) / (hi - lo + 1e-6) * 255, 0, 255).astype(np.uint8)  # noqa: E731
    cl = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    return cl.apply(f(a)), cl.apply(f(b))


def pair_dz(a, b, yh: float):
    g0, g1 = to_u8_pair(a, b)
    y_lo = int(max(yh + 40, 150))
    mask = np.zeros((H, W), np.uint8)
    mask[y_lo:H - 8, 8:W - 8] = 255
    p0 = cv2.goodFeaturesToTrack(g0, maxCorners=300, qualityLevel=0.01, minDistance=6, mask=mask)
    if p0 is None or len(p0) < MIN_PTS:
        return np.nan, 0, np.nan
    p1, st, _ = cv2.calcOpticalFlowPyrLK(g0, g1, p0, None, **LK)
    pb, st2, _ = cv2.calcOpticalFlowPyrLK(g1, g0, p1, None, **LK)
    good = (st.ravel() == 1) & (st2.ravel() == 1) & (np.linalg.norm((pb - p0).reshape(-1, 2), axis=1) < 1.0)
    y0, y1 = p0.reshape(-1, 2)[good, 1], p1.reshape(-1, 2)[good, 1]
    keep = (y1 > yh + 20) & (y1 < H)
    if MIN_DY > 0:  # 0이면 기존 동작 그대로(음의 dy도 유지)
        keep &= (y1 - y0) >= MIN_DY
    if keep.sum() < MIN_PTS:
        return np.nan, int(keep.sum()), np.nan
    dz = HF0 * (1.0 / (y0[keep] - yh) - 1.0 / (y1[keep] - yh))
    yk = y0[keep]
    up, lo = dz[yk < np.median(yk)], dz[yk >= np.median(yk)]
    ratio = float(np.median(up) / np.median(lo)) if len(up) >= 5 and len(lo) >= 5 and np.median(lo) > 0.05 else np.nan
    return float(np.median(dz)), int(keep.sum()), ratio


def run_session(args):
    session, yh = args
    try:
        p, n, x, y, chg, ts = gps_track(session)
    except (OSError, KeyError, ValueError) as e:
        print(f"[skip] {session}: {e}", flush=True)
        return []
    cand = []
    for k in range(len(chg) - M_UPD):
        u = chg[k:k + M_UPD + 1]
        seg = np.hypot(np.diff(x[u]), np.diff(y[u])).sum()
        d = math.hypot(x[u[-1]] - x[u[0]], y[u[-1]] - y[u[0]])
        if seg <= 0 or d / seg < STRAIGHT_MIN:
            continue
        v = d / M_UPD  # 갱신 1 s 가정
        if V_MIN <= v <= V_MAX:
            cand.append((int(u[0]), int(u[-1]), d, v))
    if not cand:
        return []
    pick = [cand[i] for i in np.unique(np.linspace(0, len(cand) - 1, N_WIN).astype(int))]
    fpn = 0.0
    if FPN:
        st = [read_frame(p, int(i)).copy() for i in np.unique(np.linspace(EDGE_SKIP, n - EDGE_SKIP, FPN_N).astype(int))]
        med = np.median(np.stack([X.to_celsius(r) for r in st if not X.is_blank(r)]), axis=0).astype(np.float32)
        fpn = med - cv2.GaussianBlur(med, (0, 0), FPN_SIG)  # 고주파 고정 무늬만
    rows = []
    for a, b, d_gps, v in pick:
        raws = [read_frame(p, i).copy() for i in range(a, b + 1)]
        if any(X.is_blank(r) for r in raws):
            continue
        frames = [X.to_celsius(r) - fpn for r in raws]
        dzs, npts, rr = [], [], []
        for f0, f1 in zip(frames[:-1], frames[1:]):
            dz, m, r = pair_dz(f0, f1, yh)
            dzs.append(dz)
            npts.append(m)
            rr.append(r)
        dzs = np.array(dzs)
        ok = np.isfinite(dzs)
        if ok.mean() < 0.8:
            continue
        d_img = float(np.sum(np.where(ok, dzs, np.nanmedian(dzs))))  # 빠진 쌍은 창 중앙값으로 채움
        if d_img <= 0.5:
            continue
        rows.append(dict(session=session, y_h=yh, f_start=a, f_end=b, n_pairs=len(dzs), ok_frac=round(float(ok.mean()), 2),
                         pts_med=int(np.median(npts)), up_lo=round(float(np.nanmedian(rr)), 3) if np.isfinite(rr).any() else np.nan,
                         dt_ts=ts[b] - ts[a], v_gps=round(v, 2), d_gps=round(d_gps, 2), d_img=round(d_img, 2),
                         hf=round(HF0 * d_gps / d_img, 1)))
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--horizon", default="results/poc_H_horizon_20261228_v2/horizon_sessions.csv")
    ap.add_argument("--quality", default="results/poc_Q_quality_20261228/quality_flags.csv")
    ap.add_argument("--out", required=True)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--sessions", nargs="*")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=False)
    t0 = time.time()
    hz = pd.read_csv(args.horizon).merge(pd.read_csv(args.quality)[["session", "quality_ok"]], on="session")
    use = hz[hz.quality_ok & (hz.n_windows >= 10) & (hz.y_iqr <= 45)]
    if args.sessions:
        use = use[use.session.isin(args.sessions)]
    X.raw_path("20260814_235836", ".att")
    with Pool(args.workers) as pool:
        res = pool.map(run_session, list(zip(use.session, use.y_h)), chunksize=1)
    Wn = pd.DataFrame([r for a in res for r in a])
    Wn.to_csv(out / "scale_windows.csv", index=False)
    S = Wn.groupby("session").agg(n_win=("hf", "size"), hf=("hf", "median"),
                                   hf_p25=("hf", lambda s: s.quantile(0.25)), hf_p75=("hf", lambda s: s.quantile(0.75)),
                                   v_med=("v_gps", "median"), pts=("pts_med", "median"), up_lo=("up_lo", "median"),
                                   dt_ts=("dt_ts", "median")).reset_index()
    S = S.merge(use[["session", "tod", "y_h", "y_iqr"]], on="session")
    S["hf_iqr"] = S.hf_p75 - S.hf_p25
    S["hfov_deg_if_h1.8"] = (2 * np.degrees(np.arctan((W / 2) / (S.hf / 1.8)))).round(1)
    S.round(2).to_csv(out / "scale_sessions.csv", index=False)
    cfg = dict(created=time.strftime("%Y-%m-%d"), fpn=FPN, min_dy=MIN_DY, hf0=HF0, m_upd=M_UPD, n_win=N_WIN, v_range=(V_MIN, V_MAX), straight_min=STRAIGHT_MIN,
               min_pts=MIN_PTS, lk=dict(win=21, levels=4, fb_px=1.0), deterministic="linspace windows, no RNG",
               n_sessions=len(S), runtime_s=round(time.time() - t0, 1), opencv=cv2.__version__)
    (out / "config.json").write_text(json.dumps(cfg, indent=1), encoding="utf-8")
    with pd.option_context("display.width", 200, "display.max_rows", 200):
        print(S.round(1).sort_values(["tod", "session"]).to_string(index=False))
        print("all windows H*f median", Wn.hf.median(), "sessions median", S.hf.median())
    print(f"done ({time.time() - t0:.0f}s) -> {out}")


if __name__ == "__main__":
    main()
