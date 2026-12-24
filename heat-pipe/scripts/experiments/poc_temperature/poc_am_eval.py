"""PoC 실험 A-M 평가: 학습된 EfficientAD를 실험 A 주입 데이터에 적용해 같은 지표로 기준선과 비교.

흐름 (docs/POC_EXPERIMENT_A_M_PLAN_20261223.md §5)
  1) 실험 A의 clean/injected uint16 프레임 → poc_am_inputs.render(mode) → 학습과 같은 transform(256, gray→3ch)
  2) 모델 combined_map(256×256) → 384×288로 bilinear 복원 → 노면 ROI(행 158~287) 크롭
  3) 임계값 보정: 비주입 프레임의 프레임당 오탐(연결영역, 면적 ≥ 20 px)이 기준선(robust_zscore σ45)과
     같아지도록 이분 탐색. 모델 맵은 z 단위가 아니라 고정 임계값 3을 쓸 수 없기 때문.
  4) poc_a_synthetic.frame_metrics / summarize로 실험 A와 같은 표 생성

실행 (heat-pipe/ 에서):
    python scripts/experiments/poc_temperature/poc_am_eval.py --checkpoint <ckpt> --mode fixed \
        --render-config data/poc_am_20261223_v2/render_config.json \
        --run results/poc_A_synthetic_20261222 --out results/poc_A_M_<날짜>_efficientad_fixed/eval
    구동 확인: --random-init --max-frames 2 --device cpu
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import cv2
import numpy as np
import pandas as pd
import torch

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from datasets.dataset import get_efficientad_transforms  # noqa: E402
from models.efficientad import EfficientAD  # noqa: E402
from re_testbed.roi import default_analysis_roi  # noqa: E402
from scripts.experiments.poc_temperature.poc_a_synthetic import (  # noqa: E402
    DELTAS, H, SEED, TOP_FRAC, W, WIDTHS_M, components, frame_metrics, gaussian_field, summarize,
)
from scripts.experiments.poc_temperature.poc_am_inputs import render  # noqa: E402
from PIL import Image  # noqa: E402

BASELINE_METHOD = "robust_zscore"


def load_model(ckpt_path: str | None, device: torch.device, variant: str = "M") -> EfficientAD:
    model = EfficientAD.build_default(variant=variant, in_channels=3).to(device)
    if ckpt_path:
        ckpt = torch.load(ckpt_path, map_location=device, weights_only=False)
        model.teacher.load_state_dict(ckpt["teacher"])
        model.student.load_state_dict(ckpt["student"])
        model.autoencoder.load_state_dict(ckpt["autoencoder"])
        if "teacher_feat_mu" in ckpt:
            model.set_teacher_feature_normalization(ckpt["teacher_feat_mu"].to(device),
                                                    ckpt["teacher_feat_sigma"].to(device))
        for key in ["q_a_st", "q_b_st", "q_a_ae", "q_b_ae", "calibrated", "score_alpha"]:
            if key in ckpt:
                getattr(model, key).copy_(ckpt[key].to(device))
    model.eval()
    return model


class MapScorer:
    def __init__(self, model: EfficientAD, mode: str, fixed_range, device, map_key: str, batch: int):
        self.model, self.mode, self.fr, self.device = model, mode, fixed_range, device
        self.map_key, self.batch = map_key, batch
        self.tfm = get_efficientad_transforms(256, three_channel_from_gray=True)
        _, self.y0, _, self.y1 = default_analysis_roi((H, W), TOP_FRAC)

    @torch.no_grad()
    def __call__(self, raws: np.ndarray) -> np.ndarray:
        """uint16 raw (N,H,W) → 노면 ROI 점수맵 (N, y1-y0, W) float32."""
        out = []
        for i in range(0, len(raws), self.batch):
            x = torch.stack([
                self.tfm(Image.fromarray(render(r.astype(np.float32) / 100.0, self.mode, self.fr)))
                for r in raws[i:i + self.batch]
            ]).to(self.device)
            maps = self.model(x)[self.map_key][:, 0].float().cpu().numpy()  # (B,256,256)
            for m in maps:
                full = cv2.resize(m, (W, H), interpolation=cv2.INTER_LINEAR)
                out.append(full[self.y0:self.y1].astype(np.float32))
        return np.stack(out)


def calibrate_threshold(clean_maps: np.ndarray, target_fp: float) -> float:
    """비주입 프레임 평균 연결영역 수가 target_fp가 되는 임계값 (단조 감소 가정, 이분 탐색)."""
    lo, hi = float(np.percentile(clean_maps, 50)), float(clean_maps.max()) + 1e-6
    for _ in range(40):
        mid = 0.5 * (lo + hi)
        fp = np.mean([components(m, mid)[1] for m in clean_maps])
        lo, hi = (mid, hi) if fp > target_fp else (lo, mid)
    return hi


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--checkpoint")
    ap.add_argument("--random-init", action="store_true", help="구동 확인용: 학습 안 된 가중치")
    ap.add_argument("--mode", required=True, choices=["fixed", "residual", "autoscale"])
    ap.add_argument("--render-config", required=True)
    ap.add_argument("--run", required=True, help="실험 A 결과 폴더")
    ap.add_argument("--out", required=True)
    ap.add_argument("--map", default="combined_map", choices=["combined_map", "local_map", "global_map"])
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--batch", type=int, default=16)
    ap.add_argument("--max-frames", type=int, default=0, help="구동 확인용 프레임 수 제한")
    args = ap.parse_args()
    if not args.random_init and not args.checkpoint:
        raise SystemExit("--checkpoint or --random-init required")

    torch.manual_seed(SEED)
    np.random.seed(SEED)
    run, out = Path(args.run), Path(args.out)
    out.mkdir(parents=True, exist_ok=False)
    t0 = time.time()
    rc = json.loads(Path(args.render_config).read_text(encoding="utf-8"))
    fr = (rc["fixed_range"]["lo"], rc["fixed_range"]["hi"])
    device = torch.device(args.device)
    scorer = MapScorer(load_model(None if args.random_init else args.checkpoint, device), args.mode, fr,
                       device, args.map, args.batch)

    frames = pd.read_csv(run / "frames.csv")
    inj = pd.read_csv(run / "injections.csv")
    if args.max_frames:
        frames = frames.head(args.max_frames)
        inj = inj[inj.frame_id.isin(frames.frame_id)]
    clean = np.load(run / "frames_clean_raw.npy", mmap_mode="r")
    stacks = {w: np.load(run / f"frames_injected_raw_w{w:g}m.npy", mmap_mode="r") for w in WIDTHS_M}

    clean_maps = scorer(np.asarray(clean[frames.frame_id.to_numpy()]))
    clean_by_fid = dict(zip(frames.frame_id, clean_maps))
    base = pd.read_csv(run / "summary_by_condition.csv")
    target_fp = float(base.loc[base.method == BASELINE_METHOD, "fp_clean"].iloc[0])
    thr = calibrate_threshold(clean_maps, target_fp)
    print(f"clean maps {len(clean_maps)}; threshold {thr:.5f} for target FP/frame {target_fp} ({time.time() - t0:.0f}s)")

    _, y0, _, y1 = default_analysis_roi((H, W), TOP_FRAC)
    method = f"efficientad_{args.mode}"
    rows = []
    sites = inj.drop_duplicates("inj_id")
    for w in WIDTHS_M:
        sub = inj[inj.width_m == w]
        masks = {r.inj_id: (gaussian_field(r.xc, r.yc, r.sigma_x, r.sigma_y) >= 0.5)[y0:y1] for r in sub.itertuples()}
        fid = dict(zip(sub.inj_id, sub.frame_id))
        for r in sub.itertuples():
            m0 = frame_metrics(clean_by_fid[r.frame_id], masks[r.inj_id], thr)
            rows.append(dict(inj_id=r.inj_id, width_m=w, method=method, delta=0.0, mask_px=int(masks[r.inj_id].sum()), **m0))
        ids = sub.inj_id.to_numpy()
        for di, d in enumerate(DELTAS):
            maps = scorer(np.asarray(stacks[w][di, ids]))
            for iid, sm in zip(ids, maps):
                m1 = frame_metrics(sm, masks[iid], thr)
                rows.append(dict(inj_id=iid, width_m=w, method=method, delta=d, mask_px=int(masks[iid].sum()), **m1))
        print(f"width {w:g} m done ({time.time() - t0:.0f}s)")

    res = pd.DataFrame(rows)
    res.to_csv(out / "per_injection_metrics.csv", index=False)
    if not args.max_frames:  # 구동 확인(소수 프레임)에서는 요약 생략
        summarize(res, inj, np.random.default_rng(SEED + 1), n_boot=300).to_csv(
            out / "summary_by_condition.csv", index=False)
    cfg = dict(created=time.strftime("%Y-%m-%d"), checkpoint=args.checkpoint, random_init=args.random_init,
               mode=args.mode, map=args.map, fixed_range=fr, threshold=thr, target_fp_clean=target_fp,
               baseline_method=BASELINE_METHOD, n_frames=len(frames), n_sites=len(sites), seed=SEED,
               torch=torch.__version__, device=str(device), runtime_s=round(time.time() - t0, 1))
    (out / "eval_config.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"done {len(res)} rows ({time.time() - t0:.0f}s) -> {out}")


if __name__ == "__main__":
    main()
