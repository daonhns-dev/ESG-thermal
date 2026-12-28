"""PoC 실험 A 보완: 가는 구조(연석·차선·울타리) 판별 감점. 경계 오탐 줄이기 2차.

1차(poc_a_edge_suppress.py)의 국소 창 방식은 1 m 표적(66~137 px)을 흡수해 실패했다. 여기서는 점수맵(기준선 robust_zscore σ45)을
그대로 두고, 후보 봉우리마다 모양만 본다.
- 봉우리 영역: z ≥ max(HALF·봉우리값, FLOOR)인 연결 영역 중 봉우리를 포함하는 것
- 모양: 영역 좌표 2차 모멘트 → 길이/폭 비 elong = sqrt(λmax/λmin), 두께 thick = 4·sqrt(λmin) px, 면적
- 감점: elong ≥ E이면 점수 × LAMBDA (0 = 후보에서 제거). 방향은 쓰지 않는다(배관 따라 길쭉한 누수는 화면에서 세로일 수 있음)
  노면 위 원형 발열은 원근으로 화면에서 가로로 납작해진다(실험 A 밤 기하에서 ROI 위쪽 약 3.3배). 그래서 E 후보는 3·4·6
- 합성 가우시안 모양에 맞춘 필터가 되지 않도록 "가늘고 길면 감점"이라는 약한 조건만 쓴다
- 입력: results/poc_A_heldout_night_20261224/의 frames.csv·injections.csv(같은 프레임·위치), 원본 .att(int16) 읽기 전용
- 선택/확인 분리: E·LAMBDA 선택은 aug_night(8월 39세션), 확인은 tb_night(10~12월 10세션)·ref_A
- 지표: top-1/top-3, 세션 자체 비주입 프레임으로 정한 오탐 1·3개 임계값에서의 탐지율, 진단용 봉우리 모양 분포
출력: results/poc_A_thin_penalty_<날짜>/ (peaks_raw.csv.gz, summary.csv, shape_diag.csv, config.json)

실행 (heat-pipe/ 에서, E: 연결 필요):
  ../heat/Scripts/python.exe scripts/experiments/poc_temperature/poc_a_thin_penalty.py \
      --src results/poc_A_heldout_night_20261224 --out results/poc_A_thin_penalty_20261224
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
from re_testbed.algorithms import score_map  # noqa: E402
from re_testbed.roi import default_analysis_roi  # noqa: E402
import scripts.experiments.poc_temperature.poc_c_extract as X  # noqa: E402
from scripts.experiments.poc_temperature.poc_a_heldout_night import read_frame  # noqa: E402
from scripts.experiments.poc_temperature.poc_a_synthetic import H, TOP_FRAC, W, gaussian_field  # noqa: E402
from scripts.experiments.poc_temperature.poc_a_topk import peaks  # noqa: E402

SEED = 20261224
SIGMA = 45
HALF = 0.5
FLOOR = 1.5
DELTAS = [2.0, 5.0]
WIDTHS = [0.5, 1.0]
VARIANTS = {"base": None, "e3_rm": (3.0, 0.0), "e4_rm": (4.0, 0.0), "e6_rm": (6.0, 0.0),
            "e3_half": (3.0, 0.5), "e4_half": (4.0, 0.5)}
BUDGETS = (1.0, 3.0)
_G: dict = {}


def peak_shapes(z: np.ndarray, ys, xs, v):
    """봉우리마다 (elong, thick, area). 같은 임계 수준은 라벨링을 재사용."""
    out = np.zeros((len(v), 3), np.float32)
    cache = {}
    for i, (y, x, p) in enumerate(zip(ys, xs, v)):
        t = round(max(HALF * float(p), FLOOR), 2)
        if t not in cache:
            cache[t] = cv2.connectedComponents((z >= t).astype(np.uint8), connectivity=8)[1]
        lab = cache[t]
        yy, xx = np.nonzero(lab == lab[y, x])
        if len(yy) < 3:
            out[i] = (1.0, 1.0, len(yy))
            continue
        ev = np.linalg.eigvalsh(np.cov(np.vstack([xx, yy]).astype(np.float64)))
        lo, hi = max(ev[0], 0.25), max(ev[1], 0.25)
        out[i] = (np.sqrt(hi / lo), 4 * np.sqrt(lo), len(yy))
    return out


def _init(frames_csv: str, inj_csv: str):
    _G["fr"] = pd.read_csv(frames_csv).set_index("frame_id")
    inj = pd.read_csv(inj_csv)
    _G["inj"] = inj[inj.width_m.isin(WIDTHS)]


def _peaks_rows(z, mask, tag):
    ys, xs, v = peaks(z)
    sh = peak_shapes(z, ys, xs, v)
    inside = mask[ys, xs] if (mask is not None and len(ys)) else np.zeros(len(ys), bool)
    return [dict(tag, rank0=i, score=round(float(s), 3), inside=bool(n), elong=round(float(e), 2),
                 thick=round(float(t), 1), area=int(a)) for i, (s, n, (e, t, a)) in enumerate(zip(v, inside, sh))]


def _work(frame_id: int):
    _, y0, _, y1 = default_analysis_roi((H, W), TOP_FRAC)
    fr = _G["fr"].loc[frame_id]
    clean = X.to_celsius(read_frame(X.raw_path(fr.session, ".att"), int(fr.frame_idx)).copy())[y0:y1]
    kw = dict(algorithm="robust_zscore", bg_method="gaussian", bg_param=SIGMA)
    rows = _peaks_rows(score_map(clean, **kw), None, dict(frame_id=frame_id, inj_id=-1, width_m=0.0, delta=0.0))
    for r in _G["inj"][_G["inj"].frame_id == frame_id].itertuples():
        field = gaussian_field(r.xc, r.yc, r.sigma_x, r.sigma_y)[y0:y1]
        mask = field >= 0.5
        for d in DELTAS:
            img = (clean + np.round(d * field * 100.0) / 100.0).astype(np.float32)
            rows += _peaks_rows(score_map(img, **kw), mask,
                                dict(frame_id=frame_id, inj_id=r.inj_id, width_m=r.width_m, delta=d))
    return rows


def apply_variant(R: pd.DataFrame, spec) -> pd.Series:
    if spec is None:
        return R.score
    e, lam = spec
    return R.score.where(R.elong < e, R.score * lam)


def summarize(R: pd.DataFrame, frames: pd.DataFrame, out: Path) -> pd.DataFrame:
    R = R.join(frames.set_index("frame_id")[["session", "group"]], on="frame_id")
    rows = []
    for vname, spec in VARIANTS.items():
        R["s"] = apply_variant(R, spec)
        Rk = R[R.s >= 1.0]  # 감점으로 1 미만이 되면 후보에서 빠진다(peaks의 PEAK_MIN과 같은 기준)
        cl = Rk[Rk.inj_id < 0]
        thr = {}
        for sess, g in cl.groupby("session"):
            nfr = frames[frames.session == sess].shape[0]
            allv = np.sort(g.s.to_numpy())[::-1]
            for b in BUDGETS:
                k = int(b * nfr)
                thr[(sess, b)] = allv[k] if k < len(allv) else 1.0
        key = ["inj_id", "width_m", "delta"]  # inj_id는 위치 단위(폭 0.5/1/2 m가 같은 id)
        inj = Rk[Rk.inj_id >= 0].sort_values(key + ["s"], ascending=[True, True, True, False])
        inj["rank"] = inj.groupby(key).cumcount() + 1
        first = inj[inj.inside].groupby(key).agg(first_rank=("rank", "min"), best=("s", "max"))
        base = R[R.inj_id >= 0][key + ["session", "group"]].drop_duplicates(key)
        M = base.join(first, on=key)
        M["first_rank"] = M.first_rank.fillna(0)
        M["best"] = M.best.fillna(-np.inf)
        for b in BUDGETS:
            M[f"det{b:g}"] = [bb >= thr.get((s, b), np.inf) for bb, s in zip(M.best, M.session)]
        for (grp, w, d), g in M.groupby(["group", "width_m", "delta"]):
            rows.append(dict(variant=vname, group=grp, width_m=w, delta=d, n=len(g),
                             top1=round(float((g.first_rank == 1).mean()), 4),
                             top3=round(float(((g.first_rank >= 1) & (g.first_rank <= 3)).mean()), 4),
                             det1=round(float(g.det1.mean()), 4), det3=round(float(g.det3.mean()), 4)))
        nfr_g = frames.groupby("group").size()
        for grp, g in cl.groupby("group"):
            rows.append(dict(variant=vname, group=grp, width_m=0.0, delta=0.0, n=int(nfr_g[grp]),
                             clean_peaks_per_frame=round(len(g) / nfr_g[grp], 3),
                             clean_top1_elong_ge4=round(float((R[(R.inj_id < 0) & (R.group == grp) & (R.rank0 == 0)]
                                                               .elong >= 4).mean()), 4)))
    S = pd.DataFrame(rows)
    S.to_csv(out / "summary.csv", index=False)
    # 진단: 주입 영역 안 최고 봉우리 vs 비주입 프레임 상위 3개 봉우리의 모양 분포
    tru = R[(R.inj_id >= 0) & R.inside].sort_values("score", ascending=False).drop_duplicates(["inj_id", "width_m", "delta"])
    fal = R[(R.inj_id < 0) & (R.rank0 < 3)]
    diag = []
    for name, d in (("injected_best", tru), ("clean_top3", fal)):
        for (grp, w, dd), g in d.groupby(["group", "width_m", "delta"]):
            q = g.elong.quantile([0.1, 0.5, 0.9]).round(2).tolist()
            diag.append(dict(kind=name, group=grp, width_m=w, delta=dd, n=len(g), elong_p10=q[0], elong_p50=q[1],
                             elong_p90=q[2], frac_elong_ge3=round(float((g.elong >= 3).mean()), 3),
                             frac_elong_ge4=round(float((g.elong >= 4).mean()), 3),
                             frac_elong_ge6=round(float((g.elong >= 6).mean()), 3),
                             thick_p50=round(float(g.thick.median()), 1)))
    pd.DataFrame(diag).to_csv(out / "shape_diag.csv", index=False)
    return S


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--summary-only", action="store_true")
    args = ap.parse_args()
    t0 = time.time()
    src, out = Path(args.src), Path(args.out)
    frames = pd.read_csv(src / "frames.csv")
    if args.summary_only:
        R = pd.read_csv(out / "peaks_raw.csv.gz")
    else:
        out.mkdir(parents=True, exist_ok=False)
        with Pool(args.workers, initializer=_init, initargs=(str(src / "frames.csv"), str(src / "injections.csv"))) as pool:
            res = pool.map(_work, frames.frame_id.tolist(), chunksize=2)
        R = pd.DataFrame([r for a in res for r in a])
        R.to_csv(out / "peaks_raw.csv.gz", index=False)
        cfg = dict(created="2026-12-24", seed=SEED, src=str(src), sigma=SIGMA, half=HALF, floor=FLOOR,
                   variants={k: v for k, v in VARIANTS.items()}, deltas=DELTAS, widths_m=WIDTHS, budgets=BUDGETS,
                   select_on="aug_night", confirm_on=["tb_night", "ref_A"], runtime_s=round(time.time() - t0))
        (out / "config.json").write_text(json.dumps(cfg, indent=1), encoding="utf-8")
        print(f"scored ({time.time() - t0:.0f}s)", flush=True)
    S = summarize(R, frames, out)
    with pd.option_context("display.width", 250, "display.max_rows", 400):
        s = S[S.delta > 0]
        for grp in ["aug_night", "tb_night", "ref_A"]:
            print(f"== {grp}")
            print(s[s.group == grp].pivot_table(index="variant", columns=["width_m", "delta"],
                                                 values=["top1", "top3", "det1"]).round(2)
                  .reindex(list(VARIANTS)).to_string())
        print(S[S.delta == 0][["variant", "group", "clean_peaks_per_frame", "clean_top1_elong_ge4"]].to_string(index=False))
        print(pd.read_csv(out / "shape_diag.csv").to_string(index=False))
    print(f"done ({time.time() - t0:.0f}s) -> {out}")


if __name__ == "__main__":
    main()
