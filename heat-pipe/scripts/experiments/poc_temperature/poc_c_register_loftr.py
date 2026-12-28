"""PoC 실험 C0-b (LoFTR): 학습 기반 특징 매칭으로 반복 통과 프레임 정합 (docs/POC_EXPERIMENT_C_DESIGN_20261224.md §6~7).

poc_c_register.py(v3, ECC)는 세션 간 카메라 자세 차이가 크면 실패했다. LoFTR(kornia, outdoor 사전학습,
가시광 학습 모델)은 검출기 없이 전체 화면 대응을 찾으므로 큰 시점 차이에 강하다.
  1) ℃ → 1~99 백분위 정규화 → CLAHE(clip 3, 8×8) → LoFTR(B t0, A 후보) → 신뢰도 > CONF_MIN 대응점
  2) USAC_MAGSAC homography(재투영 3 px) → inlier 수. 후보 중 inlier 최대를 최적 A로
  3) 노면 ROI 세밀 대역(σ1~10) ECC로 다듬기(노면 NCC가 오를 때만 채택, poc_c_register.two_stage와 같은 규칙)
  4) 품질: inlier 수, 후보 대비(최대 / 중앙값), 노면 NCC, 왕복 일관성(B t0±2 → 같은 A, B t0+2 → t0−2 합성 오차 px)
출력: <out>/registration.csv, 육안 검수 시트, register_config.json

실행 (heat-pipe/ 에서, CPU 기본):
  ../heat/Scripts/python.exe scripts/experiments/poc_temperature/poc_c_register_loftr.py \
      --data data/poc_c_20261224 --out results/poc_C_repeat_20261224/register_loftr_dev --split dev [--cand-stride 2]
"""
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
sys.path.insert(0, str(PROJECT_ROOT))
import scripts.experiments.poc_temperature.poc_c_register as R  # noqa: E402

SEED = 20261224
CONF_MIN = 0.5
RANSAC_PX = 3.0
CLAHE = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8))


def to_tensor(raw: np.ndarray) -> torch.Tensor:
    c = R.to_celsius(raw)
    lo, hi = np.percentile(c, [1, 99])
    u = CLAHE.apply(np.clip((c - lo) / (hi - lo + 1e-6) * 255, 0, 255).astype(np.uint8))
    return torch.from_numpy(u.astype(np.float32) / 255)[None, None]


class Matcher:
    def __init__(self, device: str):
        import kornia.feature as KF
        self.dev = device
        self.m = KF.LoFTR(pretrained="outdoor").eval().to(device)

    def homography(self, tb: torch.Tensor, ta: torch.Tensor):
        """B→A homography(cv2 ECC 규약과 같음: B 좌표 → A 좌표), inlier 수, 대응점 수."""
        with torch.inference_mode():
            o = self.m({"image0": tb.to(self.dev), "image1": ta.to(self.dev)})
        k0, k1, cf = (o[k].cpu().numpy() for k in ("keypoints0", "keypoints1", "confidence"))
        sel = cf > CONF_MIN
        if sel.sum() < 8:
            return None, 0, int(sel.sum())
        Hm, inl = cv2.findHomography(k0[sel], k1[sel], cv2.USAC_MAGSAC, RANSAC_PX)
        if Hm is None:
            return None, 0, int(sel.sum())
        return Hm.astype(np.float32), int(inl.sum()), int(sel.sum())


def refine(fb, fa, H1):
    """LoFTR H에서 시작해 노면 ROI ECC. 노면 NCC가 오르고 30 px 이내 변화일 때만 채택."""
    mb = R._G["mask"]
    aw, mw = R.warp_a(fa, H1)
    n1, o1 = R.ncc_on(fb, mb, aw, mw)
    H2, _ = R.ecc_homography(fb, mb, fa, init_H=H1, levels=R.FINE_LEVELS)
    if H2 is not None:
        aw, mw = R.warp_a(fa, H2)
        n2, o2 = R.ncc_on(fb, mb, aw, mw)
        if n2 > n1 and R.grid_err(H1, H2) < 30:
            return H2, n2, o2, 2
    return H1, n1, o1, 1


def register(path: str, M: Matcher, stride: int) -> dict:
    p = Path(path)
    d = np.load(p)
    pair = p.parent.name
    A, B = pair.split("__")
    k0 = len(d["B_idx"]) // 2
    tb = {k: to_tensor(d["B_clip"][k]) for k in (k0 - 2, k0, k0 + 2)}
    cand = list(range(0, len(d["A_idx"]), stride))
    res = []
    for ai in cand:
        Hm, n_in, n_m = M.homography(tb[k0], to_tensor(d["A_frames"][ai]))
        res.append((ai, Hm, n_in, n_m))
    inl = np.array([r[2] for r in res])
    row = dict(pair_id=pair, A=A, B=B, b_t0=int(d["B_idx"][k0]), n_cand=len(cand), npz=str(p),
               inl_median=float(np.median(inl)))
    ai, H1, n_in, n_m = max(res, key=lambda r: r[2])
    if H1 is None:
        return row | dict(ok=False, inliers=0)
    fb = R.prep(d["B_clip"][k0], B)
    fa = R.prep(d["A_frames"][ai], A)
    Hm, ncc, ov, stg = refine(fb, fa, H1)
    ta = to_tensor(d["A_frames"][ai])
    Hm_m, inl_m, _ = M.homography(tb[k0 - 2], ta)
    Hm_p, inl_p, _ = M.homography(tb[k0 + 2], ta)
    Hs, inl_s, _ = M.homography(tb[k0 + 2], tb[k0 - 2])
    cons = R.grid_err(Hm_m @ Hs, Hm_p) if (Hm_m is not None and Hm_p is not None and Hs is not None) else np.nan
    srt = np.sort(inl)[::-1]
    return row | dict(ok=True, a_best=int(d["A_idx"][ai]), a_dist_gps=float(d["A_dist_m"][ai]), inliers=int(n_in),
                      matches=int(n_m), inl_ratio=round(n_in / max(n_m, 1), 3),
                      inl_second=int(srt[1]) if len(srt) > 1 else 0,
                      inl_contrast=round(float(n_in) / max(float(np.median(inl)), 1.0), 2),
                      ncc=round(ncc, 4), overlap=round(ov, 3), stage=stg,
                      H=json.dumps(np.round(Hm.astype(float), 6).tolist()),
                      inl_m2=inl_m, inl_p2=inl_p, inl_self=inl_s, cons_err_px=round(float(cons), 2))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--split", default=None, choices=[None, "dev", "eval"])
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--cand-stride", type=int, default=1, help="A 후보 간격(1 = 전부, 저장 후보는 이미 3프레임 간격)")
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--threads", type=int, default=8)
    ap.add_argument("--qa", type=int, default=32)
    args = ap.parse_args()
    torch.manual_seed(SEED)
    torch.set_num_threads(args.threads)
    t0 = time.time()
    data, out = Path(args.data), Path(args.out)
    out.mkdir(parents=True, exist_ok=False)
    tg = pd.read_csv(data / "targets.csv")
    tg = tg[tg.b_valid & (tg.a_valid_frac >= 0.99)]
    if args.split:
        tg = tg[tg.split == args.split]
    files = [str(data / r.pair_id / f"{r.B}_{int(r.b_t0):06d}.npz") for r in tg.itertuples()]
    if args.limit:
        files = files[: args.limit]
    fpn = R.session_fpn(data, set(tg.A) | set(tg.B))
    R._init(fpn)
    M = Matcher(args.device)
    rows = []
    for i, f in enumerate(files):
        rows.append(register(f, M, args.cand_stride))
        if i % 10 == 0:
            print(f"  {i}/{len(files)} ({time.time() - t0:.0f}s)", flush=True)
            pd.DataFrame(rows).to_csv(out / "registration_partial.csv", index=False)
    df = pd.DataFrame(rows).merge(tg[["pair_id", "b_t0", "tod", "split"]], on=["pair_id", "b_t0"])
    df.to_csv(out / "registration.csv", index=False)
    (out / "registration_partial.csv").unlink(missing_ok=True)
    if args.qa and df.ok.any():
        R.qa_sheet(df.assign(peak_ratio=df.inl_contrast), fpn, out, args.qa)
    import kornia
    cfg = dict(created="2026-12-24", seed=SEED, data=args.data, split=args.split, matcher="kornia LoFTR outdoor",
               kornia=kornia.__version__, torch=torch.__version__, device=args.device, conf_min=CONF_MIN,
               ransac_px=RANSAC_PX, clahe=[3.0, 8], cand_stride=args.cand_stride, n=len(df),
               runtime_s=round(time.time() - t0))
    (out / "register_config.json").write_text(json.dumps(cfg, indent=1), encoding="utf-8")
    cols = ["inliers", "inl_contrast", "ncc", "cons_err_px", "overlap"]
    with pd.option_context("display.width", 220):
        print(df[df.ok].groupby(["tod", "split"])[cols].quantile([0.25, 0.5, 0.75]).round(2).to_string())
    print(f"done {len(df)} ({time.time() - t0:.0f}s) -> {out}")


if __name__ == "__main__":
    main()
