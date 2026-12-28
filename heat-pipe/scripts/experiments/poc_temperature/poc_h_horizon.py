"""PoC 과제: 세션별 수평선(소실점 행) 자동 추정 v2 (CPU, 모델 없음).

목적: 노면 ROI 위쪽 경계(먼 노면 도색 제외), 낮 경계 감점 원근 보정, m→px 해석에 쓸 세션별 수평선 행 y_h.
지금까지는 세션 3개만 육안 값(140209·131222 = 110, 235836 = 40)을 썼고, 다른 세션은 40으로 가정했다.

방법: 직선 소실점 투표
  1) 세션 전체에서 고르게 N_FRAMES장(앞뒤 EDGE_SKIP 제외, 빈 프레임 제외). 순서대로 읽어 HDD 탐색을 줄인다
  2) 프레임 ℃ → 1~99 분위 정규화 8bit → LSD 선분 검출
  3) 선분 필터: 길이 ≥ MIN_LEN, 수평에서 ANG_MIN~ANG_MAX도 (수평·수직선 제외: 수직선은 모든 행을 같은 x로 지나 가짜 봉우리를 만든다)
  4) 선분을 직선으로 늘려 확장 격자에 가중치(길이, 프레임 합 1)를 더한다. **선분 자기 구간(± EXT_MARGIN 행)은 투표하지 않는다**
     - v1은 자기 구간까지 투표해서 울타리·연석이 화면 안에서 교차하는 점에 가짜 봉우리가 생겼다(0815_003601: 137, 육안 약 35)
  5) 연속 WIN장 창마다 누적 지도 → 가우시안(σ = SMOOTH 칸) → 탐색 범위(x −W/4~1.25W, y ≤ Y_MAX) 최댓값 = 창별 소실점
  6) 세션 y_h = 창별 y의 중앙값. 신뢰도 = 창별 y의 IQR(p25~p75), 그리고 전체 누적 지도 봉우리(y_pool)와의 차
  - 카메라 자세는 세션 안에서 거의 일정하다(진단: diag/*_strip.png). 창별 흔들림은 대부분 추정 잡음(굽은 길·교차로·옆 방향 장면)
  - roll은 0으로 가정한다.

검증: 육안 값 3세션, 그리고 세션별 대표 프레임에 추정선을 그린 접촉 시트(sheet_*.png)로 사람이 확인.
출력: results/poc_H_horizon_<날짜>[_v2]/ (horizon_sessions.csv, window_track.csv, sheet_*.png, config.json)

실행 (heat-pipe/ 에서, E: 연결 필요):
  ../heat/Scripts/python.exe scripts/experiments/poc_temperature/poc_h_horizon.py --out results/poc_H_horizon_20261228_v2
"""
import argparse
import json
import platform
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

H, W = 288, 384
FRAME_BYTES = H * W * 2
N_FRAMES = 240
WIN = 8
WIN_STEP = 4
EDGE_SKIP = 150
MIN_LEN = 20.0
ANG_MIN, ANG_MAX = 12.0, 78.0
EXT_MARGIN = 10  # px
CELL = 2  # px
GX0, GX1 = -W // 2, W + W // 2
GY0, GY1 = -H // 3, H
X_RANGE = (-W // 4, W + W // 4)
Y_MAX = 200
SMOOTH = 2.0  # 칸
QC_MAX_IQR = 30.0
MANUAL = {"20260813_140209": 110, "20260814_131222": 110, "20260814_235836": 40}  # poc_a_synthetic.HORIZON_ROW
LOCAL_ATT = PROJECT_ROOT / "data"  # 로컬 복사본 .att (140209, 230106)


def read_frame(path: Path, idx: int) -> np.ndarray:
    with open(path, "rb") as fh:
        fh.seek(8 + idx * FRAME_BYTES)
        return np.frombuffer(fh.read(FRAME_BYTES), "<u2").reshape(H, W)


def to_u8(c: np.ndarray) -> np.ndarray:
    lo, hi = np.percentile(c, [1, 99])
    return np.clip((c - lo) / (hi - lo + 1e-6) * 255, 0, 255).astype(np.uint8)


def segments(img8: np.ndarray) -> np.ndarray:
    lsd = cv2.createLineSegmentDetector(cv2.LSD_REFINE_STD)
    lines = lsd.detect(cv2.GaussianBlur(img8, (3, 3), 0))[0]
    if lines is None:
        return np.zeros((0, 4), np.float32)
    s = lines.reshape(-1, 4)
    dx, dy = s[:, 2] - s[:, 0], s[:, 3] - s[:, 1]
    ln = np.hypot(dx, dy)
    ang = np.degrees(np.arctan2(np.abs(dy), np.abs(dx)))
    return s[(ln >= MIN_LEN) & (ang >= ANG_MIN) & (ang <= ANG_MAX)]


def vote(segs: np.ndarray, acc: np.ndarray) -> None:
    """선분의 연장선(자기 구간 ± EXT_MARGIN 밖)을 누적 격자에 그린다. 격자 행마다 한 칸, 프레임 총 가중치 1."""
    if len(segs) == 0:
        return
    ln = np.hypot(segs[:, 2] - segs[:, 0], segs[:, 3] - segs[:, 1])
    wts = np.minimum(ln, 100.0)
    wts = wts / wts.sum()
    gh, gw = acc.shape
    ys = np.arange(gh) * CELL + GY0 + CELL / 2
    for (x0, y0, x1, y1), wt in zip(segs, wts):
        xs = x0 + (ys - y0) * (x1 - x0) / (y1 - y0)
        gx = np.floor((xs - GX0) / CELL).astype(int)
        lo, hi = min(y0, y1) - EXT_MARGIN, max(y0, y1) + EXT_MARGIN
        ok = (gx >= 0) & (gx < gw) & ((ys < lo) | (ys > hi))
        np.add.at(acc, (np.nonzero(ok)[0], gx[ok]), wt)


def peak(acc: np.ndarray) -> tuple[float, float, float]:
    a = cv2.GaussianBlur(acc, (0, 0), SMOOTH)
    xs = np.arange(a.shape[1]) * CELL + GX0 + CELL / 2
    ys = np.arange(a.shape[0]) * CELL + GY0 + CELL / 2
    a[:, (xs < X_RANGE[0]) | (xs > X_RANGE[1])] = 0
    a[ys > Y_MAX, :] = 0
    iy, ix = np.unravel_index(np.argmax(a), a.shape)
    return float(xs[ix]), float(ys[iy]), float(a[iy, ix] / (a.mean() + 1e-12))


def att_path(session: str) -> tuple[Path, str]:
    lp = LOCAL_ATT / f"{session}.att"
    return (lp, "att_local") if lp.exists() else (X.raw_path(session, ".att"), "att_E")


def run_session(session: str) -> dict:
    p, src = att_path(session)
    n = (p.stat().st_size - 8) // FRAME_BYTES
    lo, hi = (EDGE_SKIP, n - EDGE_SKIP) if n > 2 * EDGE_SKIP + WIN else (0, n - 1)
    idx = np.unique(np.linspace(lo, hi, N_FRAMES).astype(int))
    gh, gw = (GY1 - GY0) // CELL, (GX1 - GX0) // CELL
    accs, used, nseg, rep = [], [], [], None
    for i in idx:
        raw = read_frame(p, int(i))
        if X.is_blank(raw):
            continue
        img8 = to_u8(X.to_celsius(raw.copy()))
        s = segments(img8)
        a = np.zeros((gh, gw), np.float32)
        vote(s, a)
        accs.append(a)
        used.append(int(i))
        nseg.append(len(s))
    track = []
    for j in range(0, max(len(accs) - WIN + 1, 0), WIN_STEP):
        xv, yv, pr = peak(sum(accs[j:j + WIN]))
        track.append(dict(session=session, frame=used[j + WIN // 2], x_win=xv, y_win=yv, pr=round(pr, 2)))
    hh = int(session.split("_")[1][:2])
    base = dict(session=session, tod="night" if (hh >= 19 or hh < 6) else "day", source=src, n_frames=len(used),
                n_windows=len(track), seg_per_frame=round(float(np.mean(nseg)), 1) if nseg else 0.0,
                manual=MANUAL.get(session, np.nan))
    if not track:
        return dict(base, y_h=np.nan, _track=track, _rep=None)
    pool = sum(accs)
    xp, yp, prp = peak(pool)
    yw = np.array([t["y_win"] for t in track])
    q25, q50, q75 = np.percentile(yw, [25, 50, 75])
    mid = len(used) // 2
    raw = read_frame(p, used[mid])
    rep = to_u8(X.to_celsius(raw.copy()))
    return dict(base, y_h=round(float(q50), 1), y_iqr=round(float(q75 - q25), 1), y_p25=round(float(q25), 1),
                y_p75=round(float(q75), 1), y_pool=round(yp, 1), vp_x=round(float(np.median([t["x_win"] for t in track])), 1),
                peak_ratio=round(prp, 2), qc_ok=bool(q75 - q25 <= QC_MAX_IQR and abs(yp - q50) <= QC_MAX_IQR),
                _track=track, _rep=rep)


def _safe_run(session: str) -> dict | None:
    """세션 하나가 읽기 오류(잘린 파일·드라이브 끊김)로 실패해도 나머지는 계속한다."""
    try:
        return run_session(session)
    except (OSError, KeyError, ValueError) as e:
        print(f"[skip] {session}: {e}", flush=True)
        return None


def draw(rep: np.ndarray, r: dict) -> np.ndarray:
    img = cv2.applyColorMap(rep, cv2.COLORMAP_INFERNO)
    img = cv2.resize(img, None, fx=2, fy=2, interpolation=cv2.INTER_NEAREST)
    for key, col in (("y_p25", (0, 140, 0)), ("y_p75", (0, 140, 0)), ("y_h", (0, 255, 0))):
        y = int(round(r[key] * 2))
        cv2.line(img, (0, y), (2 * W, y), col, 1)
    if not np.isnan(r["manual"]):
        cv2.line(img, (0, int(r["manual"] * 2)), (2 * W, int(r["manual"] * 2)), (255, 255, 0), 1)
    for yy in range(0, H, 40):
        cv2.putText(img, str(yy), (2, 2 * yy + 10), cv2.FONT_HERSHEY_SIMPLEX, 0.35, (255, 255, 255), 1)
    txt = f"{r['session']} {r['tod']} yh={r['y_h']:.0f} iqr={r['y_iqr']:.0f} {'ok' if r['qc_ok'] else 'LOW'}"
    cv2.putText(img, txt, (40, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)
    return img


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--sessions", nargs="*")
    args = ap.parse_args()
    out = PROJECT_ROOT / args.out
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    X.raw_path("20260814_235836", ".att")  # 색인 생성
    sessions = args.sessions or sorted(s for s in X._RAW_INDEX if s not in X.SKIP_SESSIONS)
    with Pool(args.workers) as pool:
        res = [r for r in pool.map(_safe_run, sessions) if r is not None]
    print(f"sessions: {len(res)}/{len(sessions)} ok", flush=True)
    rows, tracks, tiles = [], [], []
    for r in res:
        tracks += r.pop("_track")
        rep = r.pop("_rep")
        rows.append(r)
        if rep is not None:
            tiles.append(cv2.resize(draw(rep, r), (W, H)))
    df = pd.DataFrame(rows)
    df.to_csv(out / "horizon_sessions.csv", index=False)
    pd.DataFrame(tracks).to_csv(out / "window_track.csv", index=False)
    for k in range(0, len(tiles), 12):
        chunk = tiles[k:k + 12]
        chunk += [np.zeros_like(chunk[0])] * (12 - len(chunk))
        sheet = np.vstack([np.hstack(chunk[i:i + 3]) for i in range(0, 12, 3)])
        cv2.imwrite(str(out / f"sheet_{k // 12:02d}.png"), sheet)
    cfg = dict(created="2026-12-28", version="v2", n_frames=N_FRAMES, win=WIN, win_step=WIN_STEP, edge_skip=EDGE_SKIP,
               min_len=MIN_LEN, ang=[ANG_MIN, ANG_MAX], ext_margin=EXT_MARGIN, cell=CELL, grid=[GX0, GX1, GY0, GY1],
               x_range=X_RANGE, y_max=Y_MAX, smooth=SMOOTH, qc_max_iqr=QC_MAX_IQR, manual=MANUAL,
               n_sessions=len(df), runtime_s=round(time.time() - t0, 1), deterministic="frame choice by linspace, no RNG",
               env=dict(python=platform.python_version(), opencv=cv2.__version__, numpy=np.__version__))
    (out / "config.json").write_text(json.dumps(cfg, indent=1), encoding="utf-8")
    with pd.option_context("display.width", 220, "display.max_rows", 200):
        print(df.to_string(index=False))
    print(f"done {len(df)} sessions ({time.time() - t0:.0f}s) -> {out}")


if __name__ == "__main__":
    main()
