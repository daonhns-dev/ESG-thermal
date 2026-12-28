"""PoC 실험 A 임계값 독립 검증: 실험 A 밤 세션(20260814_235836)에서 정한 후보 임계값이 다른 밤 세션에서도 통하는지.

top-k 재평가(poc_a_topk.py)의 FROC 임계값은 같은 평가 세션의 비주입 프레임으로 정했다. 여기서는 그 임계값을 고정하고,
다른 밤 세션(8월 나머지 밤 + 10~12월 실증 밤)의 원본 .att에서 새 프레임을 뽑아 같은 합성 발열을 넣는다.
- 프레임: 세션마다 무작위 N_PER_SESSION장(빈 프레임 제외, 앞뒤 EDGE_SKIP 제외, 간격 MIN_GAP 이상). raw는 int16으로 읽는다(10~12월 영하)
- 주입: 실험 A와 같은 가우시안, 위치는 노면 ROI(행 158~287) 무작위 2곳, 폭 0.5/1/2 m.
  m→px는 실험 A 밤 세션 기하(수평선 행 40)를 그대로 쓴다. 새 세션의 수평선은 모르므로, 같은 px 크기 표적을
  다른 장면·잡음 위에서 보는 시험이다(실제 m 크기 해석은 세션 카메라 자세에 따라 다름)
- 점수: robust_zscore σ45·σ90, road 모드(노면 ROI 전체), 봉우리 = poc_a_topk.peaks
- 고정 임계값(실험 A 밤, top-k v2 summary_froc): FP 예산 0.5/1/2/3개/프레임에 해당하는 점수
- 지표(세션별·묶음별): 비주입 프레임의 실제 오탐 수/프레임, 고정 임계값에서의 탐지율, top-1/top-3,
  그 세션 자체로 정했을 때의 오탐 1개 임계값(참고)
- 기준(ref_A): 실험 A 세션 20260814_235836에서도 새 프레임을 뽑아 같은 방식으로 계산(재현 확인용)
- 노면 판정 없음: 주입 위치에 차량·보도가 섞인다(실험 A 밤은 노면 96/100곳)
출력: results/poc_A_heldout_night_<날짜>/ (frames.csv, per_injection.csv, clean_peaks.csv, summary_session.csv, summary_group.csv, config.json)

실행 (heat-pipe/ 에서, E: 연결 필요):
  ../heat/Scripts/python.exe scripts/experiments/poc_temperature/poc_a_heldout_night.py \
      --out results/poc_A_heldout_night_20261224
"""
import argparse
import json
import sys
import time
from multiprocessing import Pool
from pathlib import Path

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PROJECT_ROOT))
from re_testbed.algorithms import score_map  # noqa: E402
from re_testbed.roi import default_analysis_roi  # noqa: E402
import scripts.experiments.poc_temperature.poc_c_extract as X  # noqa: E402
from scripts.experiments.poc_temperature.poc_a_synthetic import H, TOP_FRAC, W, gaussian_field, px_per_m  # noqa: E402
from scripts.experiments.poc_temperature.poc_a_topk import FP_BUDGETS, peaks  # noqa: E402

SEED = 20261224
REF_SESSION = "20260814_235836"
GEOM_SESSION = REF_SESSION  # m→px 변환에 쓰는 기하(수평선 40)
N_PER_SESSION = 30
N_SLOTS = 2
EDGE_SKIP = 150
MIN_GAP = 60
MIN_VALID = 300  # 유효 프레임이 이보다 적은 세션은 제외
DELTAS = [1.0, 2.0, 3.0, 5.0, 10.0]
WIDTHS_M = [0.5, 1.0, 2.0]
SIGMAS = (45, 90)
FIXED_THR = {  # results/poc_A_topk_20261224_v2/summary_froc.csv, night
    45: {0.5: 6.013, 1.0: 5.337, 2.0: 4.694, 3.0: 4.252},
    90: {0.5: 4.812, 1.0: 4.382, 2.0: 3.854, 3.0: 3.514},
}
FRAME_BYTES = H * W * 2
_G: dict = {}


def night_sessions() -> list[tuple[str, str]]:
    """(session, group). 시작 시각 21~05시, 중복 복사본 제외, 10~12월 07시 세션 제외."""
    out = []
    for g in X.RAW_GLOBS:
        for f in sorted(X.RAW_ROOT.glob(g.replace(".atg", ".att"))):
            s = f.stem
            if s in X.SKIP_SESSIONS:
                continue
            hh = int(s.split("_")[1][:2])
            if not (hh >= 21 or hh < 5):
                continue
            grp = "ref_A" if s == REF_SESSION else ("aug_night" if s.startswith("202608") else "tb_night")
            out.append((s, grp))
    return sorted(set(out))


def read_frame(path: Path, idx: int) -> np.ndarray:
    with open(path, "rb") as fh:
        fh.seek(8 + idx * FRAME_BYTES)
        return np.frombuffer(fh.read(FRAME_BYTES), "<u2").reshape(H, W)


def pick_frames(session: str, rng: np.random.Generator) -> list[int]:
    p = X.raw_path(session, ".att")
    n = (p.stat().st_size - 8) // FRAME_BYTES
    if n < 2 * EDGE_SKIP + MIN_VALID:
        return []
    picked = []
    for c in rng.permutation(np.arange(EDGE_SKIP, n - EDGE_SKIP)):
        if any(abs(int(c) - t) < MIN_GAP for t in picked):
            continue
        if X.is_blank(read_frame(p, int(c))):
            continue
        picked.append(int(c))
        if len(picked) >= N_PER_SESSION:
            break
    return sorted(picked) if len(picked) >= N_PER_SESSION // 2 else []


def _init(frames_csv: str, inj_csv: str):
    _G["fr"] = pd.read_csv(frames_csv).set_index("frame_id")
    _G["inj"] = pd.read_csv(inj_csv)


def _work(frame_id: int):
    _, y0, _, y1 = default_analysis_roi((H, W), TOP_FRAC)
    fr = _G["fr"].loc[frame_id]
    clean = X.to_celsius(read_frame(X.raw_path(fr.session, ".att"), int(fr.frame_idx)).copy())
    rows, crow = [], []
    cpk = {}
    for sig in SIGMAS:
        pk = peaks(score_map(clean[y0:y1], algorithm="robust_zscore", bg_method="gaussian", bg_param=sig))
        cpk[sig] = pk
        crow.append(dict(frame_id=frame_id, sigma=sig, scores=json.dumps(np.round(pk[2], 3).tolist())))
    for r in _G["inj"][_G["inj"].frame_id == frame_id].itertuples():
        field = gaussian_field(r.xc, r.yc, r.sigma_x, r.sigma_y)
        mask = (field >= 0.5)[y0:y1]
        for d in [0.0] + DELTAS:
            img = clean if d == 0 else (clean + np.round(d * field * 100.0) / 100.0).astype(np.float32)
            for sig in SIGMAS:
                ys, xs, v = cpk[sig] if d == 0 else peaks(
                    score_map(img[y0:y1], algorithm="robust_zscore", bg_method="gaussian", bg_param=sig))
                inside = mask[ys, xs] if len(ys) else np.zeros(0, bool)
                rows.append(dict(inj_id=r.inj_id, frame_id=frame_id, width_m=r.width_m, sigma=sig, delta=d,
                                 first_in_rank=int(np.argmax(inside)) + 1 if inside.any() else 0,
                                 best_in=float(v[inside].max()) if inside.any() else -np.inf))
    return rows, crow


def summarize(P: pd.DataFrame, C: pd.DataFrame, frames: pd.DataFrame, out: Path):
    key = frames.set_index("frame_id")[["session", "group"]]
    P = P.join(key, on="frame_id")
    C = C.join(key, on="frame_id")
    C["s"] = C.scores.map(lambda s: np.array(json.loads(s)))
    rows = []
    for level, keys in (("session", ["group", "session"]), ("group", ["group"])):
        for kv, gc in C.groupby(keys + ["sigma"]):
            kv = kv if isinstance(kv, tuple) else (kv,)
            sig = kv[-1]
            base = dict(zip(keys, kv[:-1]), level=level, sigma=sig, n_frames=len(gc))
            allv = np.sort(np.concatenate(gc.s.to_list()))[::-1]
            k1 = len(gc)
            base["own_thr_fp1"] = round(float(allv[k1]) if k1 < len(allv) else 1.0, 3)
            for b in FP_BUDGETS:
                t = FIXED_THR[sig][b]
                base[f"fp_at_{b:g}"] = round(float(sum((s >= t).sum() for s in gc.s)) / len(gc), 3)
            gp = P[(P.sigma == sig) & P[keys[-1]].isin([kv[-2]])] if level == "session" else P[(P.sigma == sig) & (P.group == kv[0])]
            for (w, d), g in gp[gp.delta > 0].groupby(["width_m", "delta"]):
                r = dict(base, width_m=w, delta=d, n=len(g),
                         top1=round(float((g.first_in_rank == 1).mean()), 4),
                         top3=round(float(((g.first_in_rank >= 1) & (g.first_in_rank <= 3)).mean()), 4))
                for b in FP_BUDGETS:
                    r[f"det_at_{b:g}"] = round(float((g.best_in >= FIXED_THR[sig][b]).mean()), 4)
                rows.append(r)
    S = pd.DataFrame(rows)
    S[S.level == "session"].drop(columns="level").to_csv(out / "summary_session.csv", index=False)
    S[S.level == "group"].drop(columns=["level", "session"]).to_csv(out / "summary_group.csv", index=False)
    return S


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--summary-only", action="store_true")
    args = ap.parse_args()
    t0 = time.time()
    out = Path(args.out)
    if args.summary_only:
        frames = pd.read_csv(out / "frames.csv")
        P, C = pd.read_csv(out / "per_injection.csv"), pd.read_csv(out / "clean_peaks.csv")
    else:
        out.mkdir(parents=True, exist_ok=False)
        rng = np.random.default_rng(SEED)
        fr_rows, skipped = [], []
        for s, grp in night_sessions():
            idx = pick_frames(s, rng)
            if not idx:
                skipped.append(s)
                continue
            fr_rows += [dict(session=s, group=grp, frame_idx=i) for i in idx]
        frames = pd.DataFrame(fr_rows)
        frames.insert(0, "frame_id", np.arange(len(frames)))
        frames.to_csv(out / "frames.csv", index=False)
        print(f"frames {len(frames)} from {frames.session.nunique()} sessions, skipped {skipped} ({time.time() - t0:.0f}s)",
              flush=True)
        _, y0, _, y1 = default_analysis_roi((H, W), TOP_FRAC)
        inj, iid = [], 0
        for fr in frames.itertuples():
            for slot in range(N_SLOTS):
                xc, yc = float(rng.uniform(16, W - 16)), float(rng.uniform(y0 + 8, y1 - 8))
                ppm_x, ppm_y = px_per_m(GEOM_SESSION, yc)
                for w in WIDTHS_M:
                    inj.append(dict(inj_id=iid, frame_id=fr.frame_id, slot=slot, xc=round(xc, 2), yc=round(yc, 2),
                                    width_m=w, sigma_x=round(max(w * ppm_x / 2.355, 1.0), 3),
                                    sigma_y=round(max(w * ppm_y / 2.355, 1.0), 3)))
                iid += 1
        pd.DataFrame(inj).to_csv(out / "injections.csv", index=False)
        with Pool(args.workers, initializer=_init, initargs=(str(out / "frames.csv"), str(out / "injections.csv"))) as pool:
            res = pool.map(_work, frames.frame_id.tolist(), chunksize=2)
        P = pd.DataFrame([r for a, _ in res for r in a])
        C = pd.DataFrame([r for _, b in res for r in b])
        P.to_csv(out / "per_injection.csv", index=False)
        C.to_csv(out / "clean_peaks.csv", index=False)
        print(f"scored ({time.time() - t0:.0f}s)", flush=True)
        cfg = dict(created="2026-12-24", seed=SEED, ref_session=REF_SESSION, geom_session=GEOM_SESSION,
                   n_per_session=N_PER_SESSION, n_slots=N_SLOTS, edge_skip=EDGE_SKIP, min_gap=MIN_GAP,
                   deltas=DELTAS, widths_m=WIDTHS_M, sigmas=SIGMAS, fixed_thr=FIXED_THR, decode="int16/100",
                   skipped_sessions=skipped, runtime_s=round(time.time() - t0))
        (out / "config.json").write_text(json.dumps(cfg, indent=1), encoding="utf-8")
    S = summarize(P, C, frames, out)
    with pd.option_context("display.width", 250, "display.max_rows", 400):
        g = S[(S.level == "group") & (S.width_m == 1.0) & S.delta.isin([2.0, 5.0])]
        print(g[["group", "sigma", "n_frames", "own_thr_fp1", "fp_at_0.5", "fp_at_1", "fp_at_3", "delta", "n",
                 "top1", "top3", "det_at_0.5", "det_at_1", "det_at_3"]].to_string(index=False))
        s = S[(S.level == "session") & (S.width_m == 1.0) & (S.delta == 2.0) & (S.sigma == 45)]
        print(s[["group", "session", "n_frames", "own_thr_fp1", "fp_at_1", "top1", "top3", "det_at_1"]].to_string(index=False))
    print(f"done ({time.time() - t0:.0f}s) -> {out}")


if __name__ == "__main__":
    main()
