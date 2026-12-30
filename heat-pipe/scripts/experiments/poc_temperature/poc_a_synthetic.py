"""PoC 실험 A: 도로 노면 합성 발열 주입 민감도 (CPU, 모델 없음).

설계: docs/POC_DESIGN_TEMPERATURE_ANOMALY_20261222.md, docs/HANDOFF_20261222_POC_EXPERIMENT_A.md

단계
  1) 평가 세션(session_split.json의 eval_sessions)에서 프레임 선택
     - 라벨 표본 50건의 대표 프레임(vehicle/road_paint/road_surface_hotspot) + 세션별 무작위 프레임
  2) 노면 ROI(re_testbed.roi.default_analysis_roi, top_frac=0.55)에 2D 가우시안 발열(℃) 주입
     - 프레임당 주입 중심 N_SLOTS개, 같은 중심을 모든 폭·delta에 공유(조건 간 쌍 비교)
     - 주입 결과는 센서 해상도(0.01℃)로 양자화해 uint16 raw로 저장 → 실험 A-M에서 그대로 재사용
  3) re_testbed.algorithms 4종(+robust_zscore 배경 σ 변형)으로 점수맵 계산, 지표 집계
     - paired AUC(주입 전/후 같은 영역의 최대 점수), 프레임 오탐 수(z>thr 연결영역 중 주입 영역과 안 겹치는 것),
       국소화 적중률(ROI 점수맵 argmax가 주입 영역 안), 탐지율(z>thr 연결영역이 주입 영역과 겹침)

폭(m) → px 근사 (카메라 장착 사양 없음):
  평평한 노면 + 핀홀 가정. 수평선 행 y_h, 카메라 높이 H, 수평 화각 HFOV.
    가로 px/m  = (y - y_h) / H          (초점거리와 무관)
    세로 px/m  = 가로 px/m * (y - y_h) / f,  f = (W/2) / tan(HFOV/2)
  폭 w(m)는 가우시안 FWHM으로 정의: sigma = w * px/m / 2.355 (주입 중심 행 기준, 블롭 내부 원근 변화 무시)
  y_h는 세션별 차선 소실점 육안 추정, H=1.8 m(루프 장착 가정), HFOV=50° 가정.
  검산: 140209에서 y≈205·280 행 승용차 폭(약 1.8 m)이 약 87·185 px → 모델 95·170 px (±10% 내외).

실행 (heat-pipe/ 에서):
    python scripts/experiments/poc_temperature/poc_a_synthetic.py --out results/poc_A_synthetic_20261222
"""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import ndimage

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from re_testbed.algorithms import score_map  # noqa: E402
from re_testbed.roi import default_analysis_roi  # noqa: E402

SEED = 20261222
H, W = 288, 384
TOP_FRAC = 0.55  # re_testbed/configs/default.yaml roi.top_frac
Z_THR = 3.0  # re_testbed/configs/default.yaml zscore.threshold
MIN_AREA = 20  # re_testbed/configs/default.yaml candidate.min_area
DELTAS = [0.5, 1.0, 2.0, 3.0, 5.0, 7.0, 10.0]
WIDTHS_M = [0.5, 1.0, 2.0]
N_RANDOM_PER_SESSION = 50
N_SLOTS = 2
MIN_GAP_FRAMES = 150  # 무작위 프레임 간·라벨 프레임과의 최소 간격(30fps 기준 5초)
EDGE_SKIP_FRAMES = 300

CAM_HEIGHT_M = float(os.environ.get("POC_CAM_HEIGHT_M", "1.8"))  # 민감도 시험용. H·f = 1,540을 지키려면 HFOV도 같이 바꾼다
HFOV_DEG = float(os.environ.get("POC_HFOV_DEG", "50.0"))  # 12/28 영상 이동량·GPS 추정 ≈ 25.3° (poc_f_scale). 기본값은 기존 실행 재현용
HORIZON_ROW = {"20260813_140209": 110, "20260814_131222": 110, "20260814_235836": 40}

# 점수 방식: (이름, score_map kwargs). robust_zscore는 배경 σ 3종(설계안 "배경 스케일 2~3종 비교")
METHODS = [
    ("robust_zscore", dict(algorithm="robust_zscore", bg_method="gaussian", bg_param=45)),
    ("robust_zscore_g15", dict(algorithm="robust_zscore", bg_method="gaussian", bg_param=15)),
    ("robust_zscore_g90", dict(algorithm="robust_zscore", bg_method="gaussian", bg_param=90)),
    ("top_hat_zscore", dict(algorithm="top_hat_zscore")),
    ("multiscale_top_hat", dict(algorithm="multiscale_top_hat")),
    ("percentile_contrast", dict(algorithm="percentile_contrast")),
]

LABEL_CSV = PROJECT_ROOT / "results/re_testbed/label_candidates_grid4_idx1_z3/label_candidates.csv"


# ---------------------------------------------------------------- geometry / injection
def px_per_m(session: str, y: float) -> tuple[float, float]:
    yh = HORIZON_ROW[session]
    f = (W / 2) / math.tan(math.radians(HFOV_DEG / 2))
    ppm_x = max(y - yh, 1.0) / CAM_HEIGHT_M
    ppm_y = ppm_x * max(y - yh, 1.0) / f
    return ppm_x, ppm_y


def gaussian_field(xc: float, yc: float, sx: float, sy: float) -> np.ndarray:
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    return np.exp(-0.5 * (((xx - xc) / sx) ** 2 + ((yy - yc) / sy) ** 2)).astype(np.float32)


def inject_raw(clean_raw: np.ndarray, field: np.ndarray, delta: float) -> np.ndarray:
    """clean uint16 raw(℃*100) + delta*field(℃) → uint16 raw (센서 0.01℃ 양자화)."""
    out = clean_raw.astype(np.float64) + np.round(delta * field.astype(np.float64) * 100.0)
    return np.clip(out, 0, 65535).astype(np.uint16)


# ---------------------------------------------------------------- frame selection
def select_frames(dataset_root: Path, eval_sessions: list[str], rng: np.random.Generator) -> pd.DataFrame:
    labels = pd.read_csv(LABEL_CSV)
    rows = []
    for _, r in labels.iterrows():
        rows.append(
            dict(
                session=r.session,
                frame_idx=int(r.representative_frame),
                source="labeled",
                label=r.reviewer_label,
                case_id=r.case_id,
                bbox=f"{r.bbox_x0},{r.bbox_y0},{r.bbox_x1},{r.bbox_y1}",
            )
        )
    df_lab = pd.DataFrame(rows).drop_duplicates(["session", "frame_idx"])
    for s in eval_sessions:
        meta = json.loads((dataset_root / s / "metadata.json").read_text(encoding="utf-8"))
        n = int(meta["n_pairs_extracted"])
        taken = list(df_lab.loc[df_lab.session == s, "frame_idx"])
        picked = []
        cand = rng.permutation(np.arange(EDGE_SKIP_FRAMES, n - EDGE_SKIP_FRAMES))
        for c in cand:
            if all(abs(int(c) - t) >= MIN_GAP_FRAMES for t in taken + picked):
                picked.append(int(c))
            if len(picked) >= N_RANDOM_PER_SESSION:
                break
        tod = "night" if HORIZON_ROW[s] < 100 else "day"
        for c in sorted(picked):
            rows.append(dict(session=s, frame_idx=c, source=f"random_{tod}", label="", case_id="", bbox=""))
    df = pd.DataFrame(rows).drop_duplicates(["session", "frame_idx"]).reset_index(drop=True)
    df.insert(0, "frame_id", np.arange(len(df)))
    df["group"] = np.where(df.source == "labeled", "labeled_" + df.label.astype(str), df.source)
    return df


def build_injections(frames: pd.DataFrame, rng: np.random.Generator) -> pd.DataFrame:
    _, y0, _, y1 = default_analysis_roi((H, W), TOP_FRAC)
    rows = []
    inj_id = 0
    for fr in frames.itertuples():
        for slot in range(N_SLOTS):
            xc = float(rng.uniform(16, W - 16))
            yc = float(rng.uniform(y0 + 8, y1 - 8))
            for w in WIDTHS_M:
                ppm_x, ppm_y = px_per_m(fr.session, yc)
                sx = max(w * ppm_x / 2.355, 1.0)
                sy = max(w * ppm_y / 2.355, 1.0)
                rows.append(
                    dict(
                        inj_id=inj_id, frame_id=fr.frame_id, slot=slot, session=fr.session, frame_idx=fr.frame_idx,
                        group=fr.group, xc=round(xc, 2), yc=round(yc, 2), width_m=w,
                        ppm_x=round(ppm_x, 3), ppm_y=round(ppm_y, 3), sigma_x=round(sx, 3), sigma_y=round(sy, 3),
                    )
                )
            inj_id += 1  # inj_id는 (frame, slot) 단위; 폭은 별도 열
    return pd.DataFrame(rows)


# ---------------------------------------------------------------- scoring
def components(score: np.ndarray, thr: float) -> tuple[np.ndarray, int]:
    lab, n = ndimage.label(score > thr)
    if n == 0:
        return lab, 0
    areas = ndimage.sum_labels(np.ones_like(lab), lab, index=np.arange(1, n + 1))
    keep = np.zeros(n + 1, dtype=bool)
    keep[1:] = areas >= MIN_AREA
    lab = np.where(keep[lab], lab, 0)
    return lab, int(keep.sum())


def frame_metrics(score_roi: np.ndarray, mask_roi: np.ndarray, thr: float = Z_THR) -> dict:
    lab, n_comp = components(score_roi, thr)
    overlap_ids = set(np.unique(lab[mask_roi & (lab > 0)]).tolist())
    am = np.unravel_index(int(np.argmax(score_roi)), score_roi.shape)
    return dict(
        s_in=float(score_roi[mask_roi].max()) if mask_roi.any() else float("nan"),
        loc_hit=bool(mask_roi[am]),
        n_comp=n_comp,
        n_fp=n_comp - len(overlap_ids),
        detected=len(overlap_ids) > 0,
    )


_G: dict = {}


def _init_worker(out_dir: str, inj_csv: str) -> None:
    out = Path(out_dir)
    _G["clean"] = np.load(out / "frames_clean_raw.npy", mmap_mode="r")
    _G["inj"] = {w: np.load(out / f"frames_injected_raw_w{w:g}m.npy", mmap_mode="r") for w in WIDTHS_M}
    _G["inj_df"] = pd.read_csv(inj_csv)


def _score_frame(frame_id: int) -> list[dict]:
    _, y0, _, y1 = default_analysis_roi((H, W), TOP_FRAC)
    clean = _G["clean"][frame_id].astype(np.float32) / 100.0
    sub = _G["inj_df"][_G["inj_df"].frame_id == frame_id]
    clean_maps = {name: score_map(clean[y0:y1], **kw) for name, kw in METHODS}
    rows = []
    for r in sub.itertuples():
        field = gaussian_field(r.xc, r.yc, r.sigma_x, r.sigma_y)
        mask_roi = (field >= 0.5)[y0:y1]  # FWHM 타원 ∩ 노면 ROI
        n_mask = int(mask_roi.sum())
        stack = _G["inj"][r.width_m]
        for name, _ in METHODS:
            m0 = frame_metrics(clean_maps[name], mask_roi)
            rows.append(dict(inj_id=r.inj_id, width_m=r.width_m, method=name, delta=0.0, mask_px=n_mask, **m0))
        for di, d in enumerate(DELTAS):
            img = stack[di, r.inj_id].astype(np.float32) / 100.0
            for name, kw in METHODS:
                m1 = frame_metrics(score_map(img[y0:y1], **kw), mask_roi)
                rows.append(dict(inj_id=r.inj_id, width_m=r.width_m, method=name, delta=d, mask_px=n_mask, **m1))
    return rows


# ---------------------------------------------------------------- summary
def auc_mw(neg: np.ndarray, pos: np.ndarray) -> float:
    from scipy.stats import rankdata

    r = rankdata(np.r_[neg, pos])
    n0, n1 = len(neg), len(pos)
    return float((r[n0:].sum() - n1 * (n1 + 1) / 2) / (n0 * n1))


def summarize(res: pd.DataFrame, inj: pd.DataFrame, rng: np.random.Generator, n_boot: int = 300) -> pd.DataFrame:
    meta = inj[["inj_id", "frame_id", "group"]].drop_duplicates("inj_id")
    res = res.merge(meta, on="inj_id")
    base = res[res.delta == 0].set_index(["inj_id", "width_m", "method"])
    out = []
    for (w, m, d), g in res[res.delta > 0].groupby(["width_m", "method", "delta"]):
        g = g.set_index(["inj_id", "width_m", "method"])
        b = base.loc[g.index]
        pos, neg = g.s_in.to_numpy(), b.s_in.to_numpy()
        auc = auc_mw(neg, pos)
        # 프레임 단위 bootstrap 95% CI
        fids = g.frame_id.to_numpy()
        uniq = np.unique(fids)
        idx_by_f = {f: np.where(fids == f)[0] for f in uniq}
        boots = []
        for _ in range(n_boot):
            sel = np.concatenate([idx_by_f[f] for f in rng.choice(uniq, len(uniq))])
            boots.append(auc_mw(neg[sel], pos[sel]))
        out.append(
            dict(
                width_m=w, method=m, delta=d, n=len(g), auc=round(auc, 4),
                auc_lo=round(float(np.percentile(boots, 2.5)), 4), auc_hi=round(float(np.percentile(boots, 97.5)), 4),
                paired_win=round(float(np.mean(pos > neg) + 0.5 * np.mean(pos == neg)), 4),
                loc_hit=round(float(g.loc_hit.mean()), 4),
                detect_z3=round(float(g.detected.mean()), 4),
                fp_per_frame=round(float(g.n_fp.mean()), 3),
                fp_clean=round(float(b.n_comp.mean()), 3),
                # 주입 없는 프레임에서 같은 마스크에 대한 우연 값 (탐지율·적중률의 바닥선)
                detect_z3_clean=round(float(b.detected.mean()), 4),
                loc_hit_clean=round(float(b.loc_hit.mean()), 4),
            )
        )
    return pd.DataFrame(out)


def min_detectable(summary: pd.DataFrame, auc_thr=0.9, loc_thr=0.8) -> pd.DataFrame:
    rows = []
    for (w, m), g in summary.groupby(["width_m", "method"]):
        g = g.sort_values("delta")

        def first(cond):
            hit = g[cond(g)]
            return float(hit.delta.min()) if len(hit) else None

        rows.append(
            dict(
                width_m=w, method=m,
                min_dT_auc90=first(lambda x: x.auc >= auc_thr),
                min_dT_loc80=first(lambda x: x.loc_hit >= loc_thr),
                min_dT_auc90_and_loc80=first(lambda x: (x.auc >= auc_thr) & (x.loc_hit >= loc_thr)),
                fp_per_frame_clean=float(g.fp_clean.iloc[0]),
            )
        )
    return pd.DataFrame(rows)


# ---------------------------------------------------------------- main
def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset-root", default="E:/heatpipe/dataset")
    ap.add_argument("--out", required=True)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--skip-build", action="store_true", help="프레임·주입 파일이 이미 있으면 점수 계산만")
    ap.add_argument("--summary-only", action="store_true", help="per_injection_metrics.csv로 요약만 재생성")
    args = ap.parse_args()

    out = Path(args.out)
    root = Path(args.dataset_root)
    split = json.loads((out / "session_split.json").read_text(encoding="utf-8"))
    eval_sessions = split["eval_sessions"]
    rng = np.random.default_rng(SEED)
    np.random.seed(SEED)
    t0 = time.time()

    if not (args.skip_build or args.summary_only):
        if (out / "frames_clean_raw.npy").exists():
            raise SystemExit(f"{out} already has frame files; use a new folder or --skip-build")
        frames = select_frames(root, eval_sessions, rng)
        for fr in frames.itertuples():  # 출력 파일을 만들기 전에 검사한다
            a = np.load(root / fr.session / "thermal" / f"{fr.frame_idx:06d}.npy", mmap_mode="r")
            if a.min() < 0 or (a.dtype == np.uint16 and a.max() >= 32768):
                # uint16 저장·주입 경로라 영하 픽셀(10/29 이후 데이터)을 보존하지 못한다
                raise SystemExit(f"{fr.session}/{fr.frame_idx}: 영하 픽셀 있음. 이 스크립트는 8월(영상) 데이터 전용")
        frames.to_csv(out / "frames.csv", index=False, encoding="utf-8-sig")
        inj = build_injections(frames, rng)
        inj.to_csv(out / "injections.csv", index=False, encoding="utf-8-sig")
        n_f, n_i = len(frames), inj.inj_id.nunique()
        clean = np.lib.format.open_memmap(out / "frames_clean_raw.npy", "w+", np.uint16, (n_f, H, W))
        for fr in frames.itertuples():
            clean[fr.frame_id] = np.load(root / fr.session / "thermal" / f"{fr.frame_idx:06d}.npy")
        clean.flush()
        for w in WIDTHS_M:
            mm = np.lib.format.open_memmap(
                out / f"frames_injected_raw_w{w:g}m.npy", "w+", np.uint16, (len(DELTAS), n_i, H, W)
            )
            for r in inj[inj.width_m == w].itertuples():
                field = gaussian_field(r.xc, r.yc, r.sigma_x, r.sigma_y)
                for di, d in enumerate(DELTAS):
                    mm[di, r.inj_id] = inject_raw(clean[r.frame_id], field, d)
            mm.flush()
            del mm
        del clean
        print(f"built {n_f} frames, {n_i} injection sites x {len(WIDTHS_M)} widths x {len(DELTAS)} deltas "
              f"({time.time() - t0:.0f}s)")

    frames = pd.read_csv(out / "frames.csv")
    inj = pd.read_csv(out / "injections.csv")
    if args.summary_only:
        res = pd.read_csv(out / "per_injection_metrics.csv")
    else:
        with ProcessPoolExecutor(
            args.workers, initializer=_init_worker, initargs=(str(out), str(out / "injections.csv"))
        ) as ex:
            rows = [r for chunk in ex.map(_score_frame, frames.frame_id.tolist(), chunksize=4) for r in chunk]
        res = pd.DataFrame(rows)
        res.to_csv(out / "per_injection_metrics.csv", index=False)
        print(f"scored {len(res)} rows ({time.time() - t0:.0f}s)")

    summary = summarize(res, inj, np.random.default_rng(SEED + 1))
    summary.to_csv(out / "summary_by_condition.csv", index=False)
    min_detectable(summary).to_csv(out / "min_detectable_dT.csv", index=False)

    # 그룹별(차량·도색·핫스팟·무작위 낮/밤) 요약
    meta = inj[["inj_id", "group"]].drop_duplicates("inj_id")
    rg = res.merge(meta, on="inj_id")
    parts = []
    for grp, g in rg.groupby("group"):
        s = summarize(g.drop(columns="group"), inj[inj.group == grp], np.random.default_rng(SEED + 2), n_boot=50)
        s.insert(0, "group", grp)
        parts.append(s)
    pd.concat(parts).to_csv(out / "summary_by_group.csv", index=False)

    import scipy
    run_cfg = dict(
        created="2026-12-22", seed=SEED, deltas=DELTAS, widths_m=WIDTHS_M, n_slots=N_SLOTS,
        n_random_per_session=N_RANDOM_PER_SESSION, min_gap_frames=MIN_GAP_FRAMES, top_frac=TOP_FRAC,
        z_thr=Z_THR, min_area=MIN_AREA, methods={n: kw for n, kw in METHODS},
        geometry=dict(model="flat ground pinhole; width = Gaussian FWHM at center row",
                      cam_height_m=CAM_HEIGHT_M, hfov_deg=HFOV_DEG, horizon_row=HORIZON_ROW),
        injection_quantization="round(delta*field*100) added to uint16 raw",
        mask="Gaussian field >= 0.5 (FWHM ellipse) within road ROI",
        label_csv=str(LABEL_CSV.relative_to(PROJECT_ROOT)),
        files=dict(clean="frames_clean_raw.npy [frame_id,H,W] uint16",
                   injected="frames_injected_raw_w{w}m.npy [delta_idx,inj_id,H,W] uint16"),
        env=dict(python=sys.version.split()[0], numpy=np.__version__, scipy=scipy.__version__,
                 pandas=pd.__version__, platform=platform.platform(), cpu_count=os.cpu_count()),
        scoring_runtime_s=493,  # 2026-12-22 최초 실행(8 workers) 기준; --summary-only 재실행 시 덮어쓰지 않음
    )
    (out / "run_config.json").write_text(json.dumps(run_cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"done ({time.time() - t0:.0f}s) -> {out}")


if __name__ == "__main__":
    main()
