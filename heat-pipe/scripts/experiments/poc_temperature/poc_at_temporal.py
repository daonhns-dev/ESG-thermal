"""PoC 실험 A-T: 노면 좌표 프레임 누적 기준선 (2026-12-23, CPU).

배경: 실험 A에서 낮 노면은 ΔT 10℃에서도 국소화가 0.6 안팎이었다(화면 최고점을 다른 차량·구조물이 차지).
차량이 달리면 노면 고정 지점은 화면 아래로 흐르고, 앞차는 화면에서 거의 제자리다. 그래서 점수맵을
노면 좌표(BEV)로 옮겨 여러 프레임을 평균하면 노면 이상은 쌓이고 움직이는 물체는 번질 것으로 예상한다.

방법
  - 실험 A의 평가 프레임 t0와 같은 주입 위치(injections.csv)를 그대로 쓴다. t0 주변 연속 프레임 t0−K..t0+K를 읽는다.
  - 자차 이동량: 클립의 시간 평균 영상을 빼서(센서 고정 패턴·같이 달리는 앞차 제거) BEV로 옮긴 뒤,
    인접 프레임 간 세로 이동량을 NCC 최대값으로 탐색. 클립 내 등속을 가정하고 중앙값을 쓴다.
    측정 단위는 실험 A와 같은 기하 모델 좌표(평평한 노면 핀홀, H=1.8 m, HFOV 50°)라 주입·누적과 일관된다.
    (GPS 대비 약 1.8배 작게 나와 HFOV 가정이 틀렸을 가능성 있음 — 축척만 다르고 내부 일관성은 유지)
  - 주입: t0의 주입 중심을 노면 좌표 (X0, Z0)로 역투영 → 프레임 k에서 Z0 − D_k 위치로 투영해 같은 ΔT 가우시안 주입.
    폭(σ px)은 실험 A와 같은 식을 투영된 행에서 계산.
  - 점수: robust_zscore(σ45, σ90)을 프레임마다 노면 ROI에서 계산 → t0 기준 BEV 격자로 리샘플 → 관측 3회 이상 셀 평균.
  - 비교: 같은 BEV 격자에서 t0 한 장만 쓴 점수(single)와 누적 점수(temporal).
  - 지표: AUC(마스크 내 최대값, 주입 전/후), 국소화(유효 BEV 영역 argmax가 마스크 안). 마스크 = t0 FWHM 타원의 BEV 투영.

실행 (heat-pipe/ 에서):
    python scripts/experiments/poc_temperature/poc_at_temporal.py --run results/poc_A_synthetic_20261222 \
        --out results/poc_AT_temporal_20261223
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import cv2
import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from re_testbed.algorithms import score_map  # noqa: E402
from scripts.experiments.poc_temperature.poc_a_synthetic import (  # noqa: E402
    CAM_HEIGHT_M, DELTAS, H, HFOV_DEG, HORIZON_ROW, SEED, TOP_FRAC, W, WIDTHS_M, auc_mw, gaussian_field, px_per_m,
)

K_HALF = 4  # t0 ± 4 프레임 (총 9장)
MIN_OBS = 3
BEV_RES = 0.05  # m/셀
BEV_X = (-5.0, 5.0)
MAX_SHIFT_M = 3.0
F_PX = (W / 2) / math.tan(math.radians(HFOV_DEG / 2))
ROI_Y0 = int(H * TOP_FRAC)
METHODS = [("robust_zscore", 45), ("robust_zscore_g90", 90)]


# ---------------------------------------------------------------- geometry
def z_of_row(y: np.ndarray | float, yh: float):
    return F_PX * CAM_HEIGHT_M / np.maximum(np.asarray(y, dtype=np.float64) - yh, 1e-3)


def row_of_z(z, yh: float):
    return yh + F_PX * CAM_HEIGHT_M / np.asarray(z, dtype=np.float64)


class Bev:
    """t0 기준 BEV 격자. 행 = Z(먼 곳이 위), 열 = X."""

    def __init__(self, yh: float):
        self.yh = yh
        z_far, z_near = z_of_row(ROI_Y0, yh), z_of_row(H - 1, yh)
        self.zs = np.arange(z_far, z_near, -BEV_RES)
        self.xs = np.arange(BEV_X[0], BEV_X[1], BEV_RES)
        self.XX, self.ZZ = np.meshgrid(self.xs, self.zs)

    def maps(self, dz: float = 0.0):
        """프레임 k(자차가 dz만큼 전진) 이미지에서 이 격자를 샘플링할 좌표."""
        z = self.ZZ - dz
        ok = z > 0.5
        zz = np.where(ok, z, 1.0)
        u = W / 2 + F_PX * self.XX / zz
        v = self.yh + F_PX * CAM_HEIGHT_M / zz
        valid = ok & (v >= ROI_Y0) & (v <= H - 1) & (u >= 0) & (u <= W - 1)
        return u.astype(np.float32), v.astype(np.float32), valid


# ---------------------------------------------------------------- ego-motion
def estimate_shift(clip_c: np.ndarray, yh: float) -> tuple[float, float]:
    """클립(℃, N×H×W) → 프레임당 전진량(m, 모델 좌표)과 NCC 중앙값."""
    resid = clip_c - clip_c.mean(0, keepdims=True)
    bev = Bev(yh)
    u, v, valid = bev.maps(0.0)
    imgs = [cv2.remap(f, u, v, cv2.INTER_LINEAR) for f in resid]
    shifts, nccs = [], []
    max_px = int(MAX_SHIFT_M / BEV_RES)
    for a, b in zip(imgs[:-1], imgs[1:]):
        best = (0, -1.0)
        for d in range(0, max_px):
            # 전진하면 지면이 카메라 쪽(BEV 아래)으로 d칸 이동: b[d:] ≈ a[:-d]
            aa, bb = (a[:-d], b[d:]) if d else (a, b)
            mm = (valid[:-d] & valid[d:]) if d else valid
            if mm.sum() < 2000:
                break
            x, y = aa[mm] - aa[mm].mean(), bb[mm] - bb[mm].mean()
            ncc = float((x * y).sum() / (np.sqrt((x * x).sum() * (y * y).sum()) + 1e-9))
            if ncc > best[1]:
                best = (d, ncc)
        shifts.append(best[0] * BEV_RES)
        nccs.append(best[1])
    return float(np.median(shifts)), float(np.median(nccs))


# ---------------------------------------------------------------- per-frame work
_G: dict = {}


def _init(run: str, dataset_root: str) -> None:
    _G["inj"] = pd.read_csv(Path(run) / "injections.csv")
    _G["root"] = Path(dataset_root)


def _load_clip(session: str, t0: int) -> tuple[np.ndarray, list[int]]:
    meta = json.loads((_G["root"] / session / "metadata.json").read_text(encoding="utf-8"))
    n = int(meta["n_pairs_extracted"])
    idx = [t0 + k for k in range(-K_HALF, K_HALF + 1) if 0 <= t0 + k < n]
    raws = np.stack([np.load(_G["root"] / session / "thermal" / f"{i:06d}.npy") for i in idx])
    return raws, [i - t0 for i in idx]


def _score(c: np.ndarray, sigma: float) -> np.ndarray:
    out = np.full((H, W), np.nan, np.float32)
    out[ROI_Y0:] = score_map(c[ROI_Y0:], "robust_zscore", bg_method="gaussian", bg_param=sigma)
    return out


def _accumulate(maps_per_k: dict[int, np.ndarray], bev: Bev, shift: float) -> tuple[np.ndarray, np.ndarray]:
    """프레임별 점수맵 → t0 BEV 격자 누적 평균, t0 단일."""
    acc = np.zeros(bev.ZZ.shape, np.float64)
    cnt = np.zeros(bev.ZZ.shape, np.int32)
    single = np.full(bev.ZZ.shape, np.nan, np.float32)
    for k, m in maps_per_k.items():
        u, v, valid = bev.maps(k * shift)
        s = cv2.remap(np.nan_to_num(m, nan=0.0), u, v, cv2.INTER_LINEAR)
        acc[valid] += s[valid]
        cnt[valid] += 1
        if k == 0:
            single[valid] = s[valid]
    temporal = np.where(cnt >= MIN_OBS, acc / np.maximum(cnt, 1), np.nan).astype(np.float32)
    return single, temporal


def _metrics(bev_map: np.ndarray, mask: np.ndarray) -> tuple[float, bool]:
    ok = ~np.isnan(bev_map)
    m = mask & ok
    if not m.any():
        return float("nan"), False
    s_in = float(bev_map[m].max())
    flat = np.where(ok, bev_map, -np.inf)
    am = np.unravel_index(int(np.argmax(flat)), flat.shape)
    return s_in, bool(mask[am])


def _process_frame(args) -> list[dict]:
    frame_id, session, t0 = args
    yh = HORIZON_ROW[session]
    raws, ks = _load_clip(session, t0)
    if (raws == 0).any():
        return []
    clip_c = raws.astype(np.float32) / 100.0
    shift, ncc = estimate_shift(clip_c, yh)
    bev = Bev(yh)
    sites = _G["inj"][_G["inj"].frame_id == frame_id]
    rows = []
    clean_maps = {name: {k: _score(c, sig) for k, c in zip(ks, clip_c)} for name, sig in METHODS}
    clean_bev = {name: _accumulate(clean_maps[name], bev, shift) for name, _ in METHODS}
    u0, v0, valid0 = bev.maps(0.0)
    for r in sites.itertuples():
        # t0 마스크 → BEV
        mask_img = (gaussian_field(r.xc, r.yc, r.sigma_x, r.sigma_y) >= 0.5).astype(np.float32)
        mask = (cv2.remap(mask_img, u0, v0, cv2.INTER_NEAREST) > 0.5) & valid0
        z0 = float(z_of_row(r.yc, yh))
        x0 = (r.xc - W / 2) * z0 / F_PX
        fields = {}
        for k in ks:
            zk = z0 - k * shift
            if zk <= 0.5:
                continue
            yk = float(row_of_z(zk, yh))
            xk = W / 2 + F_PX * x0 / zk
            if not (0 <= yk < H + 3 * r.sigma_y and -3 * r.sigma_x < xk < W + 3 * r.sigma_x):
                continue
            ppm_x, ppm_y = px_per_m(session, yk)
            sx, sy = max(r.width_m * ppm_x / 2.355, 1.0), max(r.width_m * ppm_y / 2.355, 1.0)
            fields[k] = gaussian_field(xk, yk, sx, sy)
        for name, sig in METHODS:
            for agg, cb in zip(("single", "temporal"), clean_bev[name]):
                s0, h0 = _metrics(cb, mask)
                rows.append(dict(inj_id=r.inj_id, width_m=r.width_m, method=name, agg=agg, delta=0.0,
                                 s_in=s0, loc_hit=h0, shift_m=shift, ncc=ncc, n_inj_frames=len(fields)))
        for d in DELTAS:
            inj_maps = {name: {} for name, _ in METHODS}
            for k, c, raw in zip(ks, clip_c, raws):
                if k in fields:
                    cc = (raw.astype(np.float64) + np.round(d * fields[k] * 100.0)).astype(np.float32) / 100.0
                    for name, sig in METHODS:
                        inj_maps[name][k] = _score(cc, sig)
                else:
                    for name, _ in METHODS:
                        inj_maps[name][k] = clean_maps[name][k]
            for name, _ in METHODS:
                for agg, ib in zip(("single", "temporal"), _accumulate(inj_maps[name], bev, shift)):
                    s1, h1 = _metrics(ib, mask)
                    rows.append(dict(inj_id=r.inj_id, width_m=r.width_m, method=name, agg=agg, delta=d,
                                     s_in=s1, loc_hit=h1, shift_m=shift, ncc=ncc, n_inj_frames=len(fields)))
    return rows


# ---------------------------------------------------------------- summary
def summarize_at(res: pd.DataFrame, by: list[str]) -> pd.DataFrame:
    base = res[res.delta == 0].set_index(["inj_id", "width_m", "method", "agg"])
    out = []
    for keys, g in res[res.delta > 0].groupby(by + ["width_m", "method", "agg", "delta"]):
        g = g.set_index(["inj_id", "width_m", "method", "agg"])
        b = base.loc[g.index]
        ok = g.s_in.notna().to_numpy() & b.s_in.notna().to_numpy()
        row = dict(zip(by + ["width_m", "method", "agg", "delta"], keys if isinstance(keys, tuple) else (keys,)))
        row.update(n=int(ok.sum()), auc=round(auc_mw(b.s_in.to_numpy()[ok], g.s_in.to_numpy()[ok]), 4),
                   loc_hit=round(float(g.loc_hit.to_numpy()[ok].mean()), 4),
                   loc_hit_clean=round(float(b.loc_hit.to_numpy()[ok].mean()), 4))
        out.append(row)
    return pd.DataFrame(out)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--dataset-root", default="E:/heatpipe/dataset")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--max-frames", type=int, default=0)
    args = ap.parse_args()
    run, out = Path(args.run), Path(args.out)
    out.mkdir(parents=True, exist_ok=False)
    np.random.seed(SEED)
    t0 = time.time()
    frames = pd.read_csv(run / "frames.csv")
    if args.max_frames:
        frames = frames.head(args.max_frames)
    jobs = [(r.frame_id, r.session, int(r.frame_idx)) for r in frames.itertuples()]
    with ProcessPoolExecutor(args.workers, initializer=_init, initargs=(str(run), args.dataset_root)) as ex:
        rows = [x for chunk in ex.map(_process_frame, jobs, chunksize=2) for x in chunk]
    res = pd.DataFrame(rows)
    res.to_csv(out / "per_injection_metrics.csv", index=False)
    print(f"scored {len(res)} rows ({time.time() - t0:.0f}s)")

    labels = pd.read_csv(Path(__file__).with_name("site_surface_labels_20261223.csv"))[["inj_id", "surface", "group"]]
    labels["tod"] = np.where(labels.group == "random_night", "night", "day")
    res = res.merge(labels, on="inj_id")
    res["moving"] = np.where(res.shift_m >= 0.1, "moving", "slow_or_stopped")
    summarize_at(res, ["tod"]).to_csv(out / "summary_by_tod.csv", index=False)
    rs = res[res.surface == "road"]
    summarize_at(rs, ["tod"]).to_csv(out / "summary_by_tod_road.csv", index=False)
    summarize_at(rs, ["tod", "moving"]).to_csv(out / "summary_by_tod_road_motion.csv", index=False)
    motion = res.drop_duplicates("inj_id")[["inj_id", "tod", "shift_m", "ncc"]]
    motion.to_csv(out / "ego_motion_per_site.csv", index=False)
    cfg = dict(created="2026-12-23", seed=SEED, k_half=K_HALF, min_obs=MIN_OBS, bev_res_m=BEV_RES, bev_x=BEV_X,
               max_shift_m=MAX_SHIFT_M, methods=METHODS, geometry=dict(cam_height_m=CAM_HEIGHT_M, hfov_deg=HFOV_DEG,
               horizon_row=HORIZON_ROW), n_frames=len(frames), runtime_s=round(time.time() - t0, 1))
    (out / "run_config.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"done ({time.time() - t0:.0f}s) -> {out}")


if __name__ == "__main__":
    main()
