"""PoC 과제: 세션별 영상 품질 지표 (CPU, 모델 없음).

목적: 운영안 §5-2. C0 정답 소표본 16개 중 5개가 영상 품질 불량(잡음 0816_033106, 초점 0816_105136)이었다.
품질 불량 세션을 자동으로 표시할 지표를 만들고, 알려진 불량 세션과 탐지 성능(밤 재검증 det1)으로 확인한다.

프레임 지표 (℃ 그대로, 노면 ROI 행 158~287과 전체 화면 두 가지):
  noise   : 화소 잡음 = 1.4826 · median|c − median3x3(c)|  (℃). 모서리는 중앙값이라 영향이 작다
  stripe  : 열 줄무늬 = std(열별 중앙값(c − Gσ3(c)))  (℃). 고정 패턴 잡음
  sharp   : 초점 = p99|∇Gσ0.7(c)| / p99|∇Gσ2(c)|. 흐린 영상은 작은 척도 기울기가 커지지 않아 1에 가깝다
  contrast: p99 − p1 (℃). 장면 대비. 대비가 작으면 잡음이 상대적으로 커진다
  snr     : p95 |∇Gσ2(c)| / noise. 구조 대비 잡음
  noise_mean: mean|c − median3x3(c)| (℃). noise(중앙값)는 0.01℃ 양자화로 계단 값이 나와 보조로 둔다
  quant_step: 화면 안 서로 다른 온도 값 사이 간격의 중앙값 (℃, 전체 화면만). 8bit 양자화 세션은 0.2℃ 이상
세션 값 = 프레임 값의 중앙값. 프레임은 세션 전체에서 고르게 N_FRAMES장(빈 프레임 제외, 순차 읽기).

판정 (12/28, 87세션 접촉 시트 육안 확인으로 정함. 같은 자료로 정해서 독립 검증은 아니다):
  noisy  : full_snr < SNR_MIN. 0816_033106·032711만 해당. 다음 세션(6.5)은 탐지 0.93으로 정상
  blur   : full_sharp < SHARP_MAX 이고 full_snr < BLUR_SNR_MAX. snr 조건은 큰 방호벽 모서리로 sharp가 낮게 나온
           0814_000614(육안 선명, snr 30)를 빼기 위한 것
  coarse : full_noise < 0.01 (화소 절반 이상이 3×3 중앙값과 같음 = 거친 양자화, 0.1~0.2℃ 계단). 정보용, 거르지 않는다
  few    : 유효 프레임 < MIN_USED (빈 프레임 위주 세션)
출력: results/poc_Q_quality_<날짜>/ (quality_sessions.csv, quality_flags.csv, quality_frames.csv.gz, sheet_*.png, config.json)
실행 (heat-pipe/ 에서, E: 연결 필요):
  ../heat/Scripts/python.exe scripts/experiments/poc_temperature/poc_q_quality.py --out results/poc_Q_quality_20261228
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
from scripts.experiments.poc_temperature.poc_h_horizon import att_path, read_frame, to_u8  # noqa: E402

H, W = 288, 384
N_FRAMES = 120
EDGE_SKIP = 150
ROAD_TOP = 158
SNR_MIN = 5.0
SHARP_MAX = 1.40
BLUR_SNR_MAX = 20.0
MIN_USED = 20


def flags(df: pd.DataFrame) -> pd.DataFrame:
    f = df[["session", "tod", "n_used", "full_snr", "full_sharp", "full_noise"]].copy()
    f["few"] = f.n_used < MIN_USED
    f["noisy"] = ~f.few & (f.full_snr < SNR_MIN)
    f["blur"] = ~f.few & (f.full_sharp < SHARP_MAX) & (f.full_snr < BLUR_SNR_MAX)
    f["coarse"] = ~f.few & (f.full_noise < 0.01)
    f["quality_ok"] = ~(f.few | f.noisy | f.blur)
    return f


def frame_metrics(c: np.ndarray) -> dict:
    v = np.unique(c)
    out = {"quant_step": float(np.median(np.diff(v))) if len(v) > 1 else np.nan, "n_unique": int(len(v))}
    for name, sub in (("full", c), ("road", c[ROAD_TOP:])):
        med = cv2.medianBlur(sub, 3)
        noise = 1.4826 * float(np.median(np.abs(sub - med)))
        out[f"{name}_noise_mean"] = float(np.mean(np.abs(sub - med)))
        hp = sub - cv2.GaussianBlur(sub, (0, 0), 3)
        stripe = float(np.std(np.median(hp, axis=0)))
        g1 = cv2.GaussianBlur(sub, (0, 0), 0.7)
        g2 = cv2.GaussianBlur(sub, (0, 0), 2.0)
        m1 = np.hypot(cv2.Sobel(g1, cv2.CV_32F, 1, 0), cv2.Sobel(g1, cv2.CV_32F, 0, 1))
        m2 = np.hypot(cv2.Sobel(g2, cv2.CV_32F, 1, 0), cv2.Sobel(g2, cv2.CV_32F, 0, 1))
        p1, p99 = np.percentile(sub, [1, 99])
        out.update({f"{name}_noise": noise, f"{name}_stripe": stripe,
                    f"{name}_sharp": float(np.percentile(m1, 99) / (np.percentile(m2, 99) + 1e-6)),
                    f"{name}_contrast": float(p99 - p1),
                    f"{name}_snr": float(np.percentile(m2, 95) / (noise + 1e-3))})
    return out


def run_session(session: str) -> dict:
    p, src = att_path(session)
    n = (p.stat().st_size - 8) // (H * W * 2)
    lo, hi = (EDGE_SKIP, n - EDGE_SKIP) if n > 2 * EDGE_SKIP + 10 else (0, n - 1)
    idx = np.unique(np.linspace(lo, hi, N_FRAMES).astype(int))
    rows, n_blank, rep = [], 0, None
    for i in idx:
        raw = read_frame(p, int(i))
        if X.is_blank(raw):
            n_blank += 1
            continue
        c = X.to_celsius(raw.copy())
        rows.append(dict(session=session, frame=int(i), **frame_metrics(c)))
    hh = int(session.split("_")[1][:2])
    base = dict(session=session, tod="night" if (hh >= 19 or hh < 6) else "day", source=src,
                n_total=int(n), n_used=len(rows), blank_frac=round(n_blank / max(len(idx), 1), 3))
    if not rows:
        return dict(base, _frames=rows, _rep=None)
    fr = pd.DataFrame(rows)
    agg = {k: round(float(fr[k].median()), 4) for k in fr.columns if k not in ("session", "frame")}
    mid = rows[len(rows) // 2]["frame"]
    rep = X.to_celsius(read_frame(p, mid).copy())
    return dict(base, **agg, rep_frame=mid, _frames=rows, _rep=rep)


def _safe_run(session: str) -> dict | None:
    try:
        return run_session(session)
    except (OSError, KeyError, ValueError) as e:
        print(f"[skip] {session}: {e}", flush=True)
        return None


def sheet(df: pd.DataFrame, reps: dict, key: str, out: Path, k: int = 12) -> None:
    """지표 하위·상위 k세션의 대표 프레임(원본 해상도 오른쪽 아래 1/4 확대)을 한 장에."""
    d = df.dropna(subset=[key]).sort_values(key)
    picks = list(d.head(k).itertuples()) + list(d.tail(k).itertuples())
    tiles = []
    for r in picks:
        im = cv2.cvtColor(to_u8(reps[r.session]), cv2.COLOR_GRAY2BGR)
        crop = cv2.resize(im[H // 2:, W // 4: 3 * W // 4], (W, H), interpolation=cv2.INTER_NEAREST)
        t = np.hstack([im, crop])
        cv2.putText(t, f"{r.session} {key}={getattr(r, key):.3g}", (4, 14), cv2.FONT_HERSHEY_SIMPLEX, 0.45,
                    (0, 255, 255), 1, cv2.LINE_AA)
        tiles.append(t)
    rows = [np.hstack(tiles[i:i + 2]) for i in range(0, len(tiles), 2)]
    cv2.imwrite(str(out / f"sheet_{key}.png"), np.vstack(rows))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--sessions", nargs="*")
    ap.add_argument("--flags-only", action="store_true", help="기존 quality_sessions.csv로 판정만 다시 쓴다")
    args = ap.parse_args()
    out = PROJECT_ROOT / args.out
    if args.flags_only:
        flags(pd.read_csv(out / "quality_sessions.csv")).to_csv(out / "quality_flags.csv", index=False)
        print(f"flags -> {out / 'quality_flags.csv'}")
        return
    out.mkdir(parents=True, exist_ok=False)
    t0 = time.time()
    X.raw_path("20260814_235836", ".att")  # 색인 생성
    sessions = args.sessions or sorted(s for s in X._RAW_INDEX if s not in X.SKIP_SESSIONS)
    with Pool(args.workers) as pool:
        res = [r for r in pool.imap(_safe_run, sessions) if r is not None]
    frames = [f for r in res for f in r.pop("_frames")]
    reps = {r["session"]: r.pop("_rep") for r in res}
    reps = {k: v for k, v in reps.items() if v is not None}
    df = pd.DataFrame(res)
    df.to_csv(out / "quality_sessions.csv", index=False)
    pd.DataFrame(frames).to_csv(out / "quality_frames.csv.gz", index=False)
    flags(df).to_csv(out / "quality_flags.csv", index=False)
    for key in ("full_snr", "full_sharp", "quant_step", "full_stripe", "road_snr"):
        if key in df:
            sheet(df, reps, key, out)
    cfg = dict(script=Path(__file__).name, n_frames=N_FRAMES, snr_min=SNR_MIN, sharp_max=SHARP_MAX,
               blur_snr_max=BLUR_SNR_MAX, min_used=MIN_USED, edge_skip=EDGE_SKIP, road_top=ROAD_TOP,
               n_sessions=len(df), runtime_s=round(time.time() - t0, 1), deterministic="linspace frames, no RNG",
               python=platform.python_version(), numpy=np.__version__, opencv=cv2.__version__)
    (out / "config.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"done {len(df)} sessions ({cfg['runtime_s']}s) -> {out}")


if __name__ == "__main__":
    main()
