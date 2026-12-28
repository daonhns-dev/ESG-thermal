"""PoC 실험 A-T 정렬 편향 점검: 독립 이동량 추정(LoFTR)으로 주입 궤적과 누적 이동을 분리 (Codex 검토 2026-12-24 권고).

원 실험(poc_at_temporal.py)은 합성 발열을 추정 이동량 shift로 옮겨 넣고 같은 shift로 누적했다. 그래서 추정이 틀려도
합성 신호는 항상 정렬됐다(순환). 여기서는:
  1) 독립 추정기: LoFTR(kornia outdoor, CPU)로 (t0−4, t0)·(t0, t0+4) 원 영상(백분위 정규화+CLAHE, 시간 평균 제거 없음)의
     노면 ROI 대응점을 찾고, 각 대응 (y_a → y_b)를 평평한 노면 거리 차 z(y_a) − z(y_b)로 바꿔 중앙값 / 4 = 프레임당 전진량
  2) 교차 실험 (σ45, 1 m, ΔT 2/5/10):
     - ncc_ncc   : 주입·누적 모두 NCC 추정 (원 실험, 낙관 상한)
     - loftr_ncc : 주입 = LoFTR(실제 이동의 대리), 누적 = NCC  → 운영에서 생기는 정렬 오차를 반영
     - loftr_loftr: 주입·누적 모두 LoFTR
     LoFTR도 오차가 있으므로 loftr_ncc는 실제보다 비관적일 수 있다(두 추정기 오차의 합).
출력: results/poc_AT_alignment_20261224/ (shift_compare.csv, per_injection_metrics.csv, summary.csv)

실행 (heat-pipe/ 에서):
  ../heat/Scripts/python.exe scripts/experiments/poc_temperature/poc_at_alignment.py \
      --run results/poc_A_synthetic_20261222 --out results/poc_AT_alignment_20261224
"""
import argparse
import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import cv2
import numpy as np
import pandas as pd
import torch

PROJECT_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PROJECT_ROOT))
import scripts.experiments.poc_temperature.poc_at_temporal as T  # noqa: E402
from scripts.experiments.poc_temperature.poc_a_synthetic import H, W, gaussian_field, px_per_m  # noqa: E402

SEED = 20261224
DELTAS = [2.0, 5.0, 10.0]
WIDTH = 1.0
SIG = 45
CLAHE = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8))
VARIANTS = [("ncc_ncc", "ncc", "ncc"), ("loftr_ncc", "loftr", "ncc"), ("loftr_loftr", "loftr", "loftr")]


def to_t(c: np.ndarray) -> torch.Tensor:
    lo, hi = np.percentile(c, [1, 99])
    u = CLAHE.apply(np.clip((c - lo) / (hi - lo + 1e-6) * 255, 0, 255).astype(np.uint8))
    return torch.from_numpy(u.astype(np.float32) / 255)[None, None]


def loftr_shift(m, ca, cb, yh, gap):
    with torch.inference_mode():
        o = m({"image0": to_t(ca), "image1": to_t(cb)})
    k0, k1, cf = (o[k].numpy() for k in ("keypoints0", "keypoints1", "confidence"))
    sel = (cf > 0.5) & (k0[:, 1] >= T.ROI_Y0) & (k1[:, 1] >= T.ROI_Y0) & (k0[:, 1] > yh + 5) & (k1[:, 1] > yh + 5)
    if sel.sum() < 8:
        return np.nan, int(sel.sum())
    dz = T.z_of_row(k0[sel, 1], yh) - T.z_of_row(k1[sel, 1], yh)  # 전진하면 같은 지점이 가까워짐(>0)
    return float(np.median(dz) / gap), int(sel.sum())


def _process(args) -> list[dict]:
    frame_id, session, t0, shifts = args
    yh = T.HORIZON_ROW[session]
    raws, ks = T._load_clip(session, t0)
    if (raws == 0).any() or any(not np.isfinite(v) for v in shifts.values()):
        return []
    clip_c = raws.astype(np.float32) / 100.0
    bev = T.Bev(yh)
    sites = T._G["inj"][(T._G["inj"].frame_id == frame_id) & (T._G["inj"].width_m == WIDTH)]
    clean = {k: T._score(c, SIG) for k, c in zip(ks, clip_c)}
    u0, v0, valid0 = bev.maps(0.0)
    rows = []
    for r in sites.itertuples():
        mask_img = (gaussian_field(r.xc, r.yc, r.sigma_x, r.sigma_y) >= 0.5).astype(np.float32)
        mask = (cv2.remap(mask_img, u0, v0, cv2.INTER_NEAREST) > 0.5) & valid0
        z0 = float(T.z_of_row(r.yc, yh))
        x0 = (r.xc - W / 2) * z0 / T.F_PX
        for vname, s_inj, s_acc in VARIANTS:
            sh_i, sh_a = shifts[s_inj], shifts[s_acc]
            fields = {}
            for k in ks:
                zk = z0 - k * sh_i
                if zk <= 0.5:
                    continue
                yk = float(T.row_of_z(zk, yh))
                xk = W / 2 + T.F_PX * x0 / zk
                if not (0 <= yk < H + 3 * r.sigma_y and -3 * r.sigma_x < xk < W + 3 * r.sigma_x):
                    continue
                ppm_x, ppm_y = px_per_m(session, yk)
                sx, sy = max(r.width_m * ppm_x / 2.355, 1.0), max(r.width_m * ppm_y / 2.355, 1.0)
                fields[k] = gaussian_field(xk, yk, sx, sy)
            cb = T._accumulate(clean, bev, sh_a)
            for agg, m in zip(("single", "temporal"), cb):
                s0, h0 = T._metrics(m, mask)
                rows.append(dict(inj_id=r.inj_id, variant=vname, agg=agg, delta=0.0, s_in=s0, loc_hit=h0))
            for d in DELTAS:
                maps = {}
                for k, raw in zip(ks, raws):
                    if k in fields:
                        cc = (raw.astype(np.float64) + np.round(d * fields[k] * 100.0)).astype(np.float32) / 100.0
                        maps[k] = T._score(cc, SIG)
                    else:
                        maps[k] = clean[k]
                for agg, m in zip(("single", "temporal"), T._accumulate(maps, bev, sh_a)):
                    s1, h1 = T._metrics(m, mask)
                    rows.append(dict(inj_id=r.inj_id, variant=vname, agg=agg, delta=d, s_in=s1, loc_hit=h1))
    return rows


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--dataset-root", default="E:/heatpipe/dataset")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--summary-only", action="store_true", help="저장된 shift_compare.csv·per_injection_metrics.csv로 요약만 다시 계산")
    args = ap.parse_args()
    t_start = time.time()
    torch.manual_seed(SEED)
    torch.set_num_threads(8)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=args.summary_only)
    run = Path(args.run)
    if args.summary_only:
        S = pd.read_csv(out / "shift_compare.csv")
        R = pd.read_csv(out / "per_injection_metrics.csv")
        jobs = [s for s in S.itertuples() if np.isfinite(s.shift_loftr)]
        return summarize(S, R, out, args, jobs, t_start)
    T._init(str(run), args.dataset_root)
    frames = pd.read_csv(run / "frames.csv")
    import kornia.feature as KF
    m = KF.LoFTR(pretrained="outdoor").eval()

    sh_rows = []
    for r in frames.itertuples():
        raws, ks = T._load_clip(r.session, int(r.frame_idx))
        if (raws == 0).any() or len(ks) < 9:
            continue
        c = raws.astype(np.float32) / 100.0
        yh = T.HORIZON_ROW[r.session]
        s_ncc, ncc = T.estimate_shift(c, yh)
        a, na = loftr_shift(m, c[0], c[4], yh, 4)
        b, nb = loftr_shift(m, c[4], c[8], yh, 4)
        s_lf = float(np.nanmean([a, b])) if np.isfinite([a, b]).any() else np.nan
        sh_rows.append(dict(frame_id=r.frame_id, session=r.session, frame_idx=int(r.frame_idx), group=r.group,
                            shift_ncc=round(s_ncc, 4), ncc=round(ncc, 4), shift_loftr=round(s_lf, 4),
                            loftr_a=round(a, 4) if np.isfinite(a) else np.nan, loftr_b=round(b, 4) if np.isfinite(b) else np.nan,
                            n_match=min(na, nb)))
        if len(sh_rows) % 20 == 0:
            print(f"  shift {len(sh_rows)}/{len(frames)} ({time.time() - t_start:.0f}s)", flush=True)
    S = pd.DataFrame(sh_rows)
    S["diff"] = S.shift_loftr - S.shift_ncc
    S.to_csv(out / "shift_compare.csv", index=False)
    print(f"shifts done ({time.time() - t_start:.0f}s)", flush=True)

    jobs = [(s.frame_id, s.session, s.frame_idx, {"ncc": s.shift_ncc, "loftr": s.shift_loftr})
            for s in S.itertuples() if np.isfinite(s.shift_loftr)]
    with ProcessPoolExecutor(args.workers, initializer=T._init, initargs=(str(run), args.dataset_root)) as ex:
        rows = [x for ch in ex.map(_process, jobs, chunksize=2) for x in ch]
    R = pd.DataFrame(rows)
    R.to_csv(out / "per_injection_metrics.csv", index=False)
    summarize(S, R, out, args, jobs, t_start)


def summarize(S, R, out, args, jobs, t_start):

    lab = pd.read_csv(Path(__file__).with_name("site_surface_labels_20261224.csv"))[["inj_id", "surface", "group"]]
    lab["tod"] = np.where(lab.group == "random_night", "night", "day")
    R = R.merge(lab, on="inj_id")
    R = R[R.surface == "road"]
    base = R[R.delta == 0].set_index(["inj_id", "variant", "agg"])
    summ = []
    for (tod, v, agg, d), g in R[R.delta > 0].groupby(["tod", "variant", "agg", "delta"]):
        b = base.loc[list(zip(g["inj_id"], g["variant"], g["agg"]))]
        ok = g.s_in.notna().to_numpy() & b.s_in.notna().to_numpy()
        summ.append(dict(tod=tod, variant=v, agg=agg, delta=d, n=int(ok.sum()),
                         auc=round(T.auc_mw(b.s_in.to_numpy()[ok], g.s_in.to_numpy()[ok]), 4),
                         loc_hit=round(float(g.loc_hit.to_numpy()[ok].mean()), 4)))
    SU = pd.DataFrame(summ)
    SU.to_csv(out / "summary.csv", index=False)
    cfg = dict(created="2026-12-24", seed=SEED, run=args.run, width_m=WIDTH, deltas=DELTAS, sigma=SIG,
               variants=VARIANTS, loftr="kornia outdoor, CPU, conf>0.5, ROI rows, median dz/4 of (t0-4,t0),(t0,t0+4)",
               n_clips=len(S), n_jobs=len(jobs), runtime_s=round(time.time() - t_start))
    (out / "alignment_config.json").write_text(json.dumps(cfg, indent=1), encoding="utf-8")
    with pd.option_context("display.width", 200):
        S["tod"] = np.where(S.group == "random_night", "night", "day")
        print(S.groupby("tod")[["shift_ncc", "shift_loftr", "diff"]].describe(percentiles=[.25, .5, .75]).T.round(3).to_string())
        print(SU.pivot_table(index=["tod", "agg", "delta"], columns="variant", values="loc_hit").to_string())
    print(f"done ({time.time() - t_start:.0f}s) -> {out}")


if __name__ == "__main__":
    main()
