"""PoC 실험 A/A-M 세션 분할 (세션 단위, GPS 근접 누수 차단).

평가(주입) 세션을 고정하고, 평가 세션 궤적과 GPS상 가까운 세션은 학습에서 뺀다.
GPS 정확도가 5~30 m라서 50 m 이내 프레임이 MIN_OVERLAP_FRAMES(=30, 약 1초) 이상이면
"같은 장소 재통과"로 보고 학습에서 제외한다. GPS가 없거나 프레임이 너무 적은 세션도 제외.

실행 (heat-pipe/ 에서):
    python scripts/experiments/poc_temperature/make_session_split.py \
        --dataset-root E:/heatpipe/dataset --out results/poc_A_synthetic_20261222/session_split.json
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
from scipy.spatial import cKDTree

# 평가 세션: 낮 2개(라벨 표본 50건이 있는 세션) + 밤 1개(140209와 경로가 겹쳐 어차피 학습 불가)
EVAL_SESSIONS = ["20260813_140209", "20260814_131222", "20260814_235836"]
NEAR_M = 50.0
MIN_OVERLAP_FRAMES = 30
MIN_FRAMES = 300
LAT0, LON0 = 37.55, 126.85
M_PER_DEG_LAT, M_PER_DEG_LON = 111_000.0, 88_200.0  # 위도 37.5도 근사


def load_track(meta: dict) -> np.ndarray:
    pts = [
        (f["lat"], f["lon"])
        for f in meta.get("frames", [])
        if f.get("lat") and f.get("lon") and abs(f["lat"]) > 1 and abs(f["lon"]) > 1
    ]
    if not pts:
        return np.zeros((0, 2))
    ll = np.asarray(pts)
    return np.c_[(ll[:, 0] - LAT0) * M_PER_DEG_LAT, (ll[:, 1] - LON0) * M_PER_DEG_LON]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset-root", default="E:/heatpipe/dataset")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    root = Path(args.dataset_root)
    sessions, tracks, n_frames, start_ts = [], {}, {}, {}
    for meta_path in sorted(root.glob("2026*/metadata.json")):
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        s = meta["session"]
        sessions.append(s)
        tracks[s] = load_track(meta)
        n_frames[s] = int(meta.get("n_pairs_extracted") or len(meta.get("frames", [])))
        start_ts[s] = next((f["timestamp"] for f in meta.get("frames", []) if "timestamp" in f), None)

    eval_trees = {e: cKDTree(tracks[e]) for e in EVAL_SESSIONS}
    train, excluded, overlap = [], {}, {}
    for s in sessions:
        if s in EVAL_SESSIONS:
            continue
        if n_frames[s] < MIN_FRAMES:
            excluded[s] = f"frames {n_frames[s]} < {MIN_FRAMES}"
            continue
        if len(tracks[s]) == 0:
            excluded[s] = "no valid GPS (location leakage cannot be checked)"
            continue
        hits = {}
        for e, tree in eval_trees.items():
            d, _ = tree.query(tracks[s])
            n_near = int((d < NEAR_M).sum())
            if n_near:
                hits[e] = {"n_frames_within_50m": n_near, "frac": round(n_near / len(d), 4)}
        if hits:
            overlap[s] = hits
        if any(h["n_frames_within_50m"] >= MIN_OVERLAP_FRAMES for h in hits.values()):
            excluded[s] = "GPS track within 50 m of an eval session (same-place leakage)"
        else:
            train.append(s)

    out = {
        "created": "2026-12-22",
        "rule": (
            f"eval sessions fixed; a session is excluded from training when >= {MIN_OVERLAP_FRAMES} of its "
            f"GPS frames lie within {NEAR_M:.0f} m of any eval-session track (GPS accuracy 5-30 m), "
            f"has no valid GPS, or has < {MIN_FRAMES} frames"
        ),
        "eval_sessions": EVAL_SESSIONS,
        "train_sessions_for_A_M": train,
        "excluded_sessions": excluded,
        "overlap_with_eval": overlap,
        "session_info": {s: {"n_frames": n_frames[s], "start": start_ts[s]} for s in sessions},
    }
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"eval {len(EVAL_SESSIONS)}, train {len(train)}, excluded {len(excluded)} -> {args.out}")
    for s, r in excluded.items():
        print(f"  excluded {s}: {r}")


if __name__ == "__main__":
    main()
