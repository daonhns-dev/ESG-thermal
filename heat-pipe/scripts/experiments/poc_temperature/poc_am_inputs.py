"""PoC 실험 A-M 입력 렌더링 (℃ → 8-bit) + 학습 PNG 생성.

입력 3종 (docs/POC_EXPERIMENT_A_M_PLAN_20261223.md §2):
  fixed     : 학습 세션 공통 ℃ 범위 [lo, hi] → 0~255 (프레임 간 온도 정보 보존)
  residual  : ℃ − gaussian(σ=45) 배경, [−5, +10]℃ → 0~255
  autoscale : 프레임별 min~max → 0~255 (대조, 기존 방식)

학습 PNG는 원본 해상도(384×288) 그대로 저장하고, 256×256 리사이즈는 학습 코드의 transform이 한다.
평가 스크립트도 render()를 그대로 import해 주입 프레임을 같은 방식으로 렌더링한다.

실행 (heat-pipe/ 에서):
    python scripts/experiments/poc_temperature/poc_am_inputs.py \
        --split results/poc_A_synthetic_20261222/session_split.json --out data/poc_am_20261223
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import cv2
import numpy as np
from scipy.ndimage import gaussian_filter

MODES = ("fixed", "residual", "autoscale")
STRIDE = 30  # 1초 간격 (30 fps)
RANGE_SAMPLE_STRIDE = 300  # 고정 스케일 범위 계산용 표본 간격
RESID_BG_SIGMA = 45.0
RESID_RANGE = (-5.0, 10.0)
RANGE_PCT = (0.5, 99.5)
# 일부 세션(090845·0814_103918·0814_110349, AVI 없는 세션)은 프레임 대부분이 raw 0(빈 프레임).
# raw 0 픽셀이 하나라도 있으면 무효 프레임으로 보고 범위 계산·학습에서 제외한다.


def render(c: np.ndarray, mode: str, fixed_range: tuple[float, float] | None = None) -> np.ndarray:
    """℃ 배열(H,W) → uint8(H,W)."""
    c = c.astype(np.float32)
    if mode == "fixed":
        lo, hi = fixed_range
    elif mode == "residual":
        c = c - gaussian_filter(c, RESID_BG_SIGMA)
        lo, hi = RESID_RANGE
    elif mode == "autoscale":
        lo, hi = float(c.min()), float(c.max())
    else:
        raise ValueError(mode)
    x = (c - lo) / max(hi - lo, 1e-6)
    return np.clip(np.round(x * 255.0), 0, 255).astype(np.uint8)


def load_celsius(dataset_root: Path, session: str, idx: int) -> np.ndarray:
    return np.load(dataset_root / session / "thermal" / f"{idx:06d}.npy").astype(np.float32) / 100.0


def is_valid(raw: np.ndarray) -> bool:
    return not (raw == 0).any()


def n_frames(dataset_root: Path, session: str) -> int:
    meta = json.loads((dataset_root / session / "metadata.json").read_text(encoding="utf-8"))
    return int(meta["n_pairs_extracted"])


def compute_fixed_range(dataset_root: Path, sessions: list[str]) -> dict:
    vals = []
    for s in sessions:
        for i in range(0, n_frames(dataset_root, s), RANGE_SAMPLE_STRIDE):
            c = load_celsius(dataset_root, s, i)
            if is_valid(c):
                vals.append(c[::4, ::4].ravel())  # 공간 1/16 표본
    v = np.concatenate(vals)
    lo, hi = np.percentile(v, RANGE_PCT)
    return {"lo": round(float(lo), 2), "hi": round(float(hi), 2), "n_pixels": int(v.size),
            "percentiles": RANGE_PCT, "sample_stride": RANGE_SAMPLE_STRIDE}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset-root", default="E:/heatpipe/dataset")
    ap.add_argument("--split", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    root, out = Path(args.dataset_root), Path(args.out)
    if out.exists():
        raise SystemExit(f"{out} already exists; use a new folder")
    split = json.loads(Path(args.split).read_text(encoding="utf-8"))
    sessions = split["train_sessions_for_A_M"]
    t0 = time.time()

    fr = compute_fixed_range(root, sessions)
    print(f"fixed range {fr['lo']}~{fr['hi']} C ({time.time() - t0:.0f}s)")

    dirs = {m: out / m / "train" / "normal" for m in MODES}
    for d in dirs.values():
        d.mkdir(parents=True)
    index, skipped = [], {}
    for s in sessions:
        for i in range(0, n_frames(root, s), STRIDE):
            c = load_celsius(root, s, i)
            if not is_valid(c):
                skipped[s] = skipped.get(s, 0) + 1
                continue
            name = f"{s}_{i:06d}.png"
            for m in MODES:
                cv2.imwrite(str(dirs[m] / name), render(c, m, (fr["lo"], fr["hi"])))
            index.append({"session": s, "frame_idx": i, "file": name})
    cfg = {
        "created": "2026-12-23", "split_file": args.split, "train_sessions": sessions, "stride": STRIDE,
        "n_frames": len(index), "skipped_invalid_frames": skipped, "fixed_range": fr, "residual": {"bg_sigma": RESID_BG_SIGMA, "range": RESID_RANGE},
        "modes": MODES, "resolution": "384x288 original; resized to 256x256 by training transforms",
    }
    (out / "render_config.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    with open(out / "train_index.csv", "w", encoding="utf-8") as f:
        f.write("session,frame_idx,file\n")
        f.writelines(f"{r['session']},{r['frame_idx']},{r['file']}\n" for r in index)
    print(f"skipped invalid (raw 0) frames: {skipped}")
    print(f"wrote {len(index)} frames x {len(MODES)} modes -> {out} ({time.time() - t0:.0f}s)")


if __name__ == "__main__":
    main()
