"""PoC 참고 확인용 프레임 선택: 탐지 평가에 한 번도 안 쓴 짧은 밤 세션 (12/30, 1회용).

배경: 밤 확인 세트(tb_night)를 11회 봐서 수치가 낙관적이다. 원본 88세션 중 탐지 평가에 안 쓴 밤 세션은
12~39 s짜리 6개뿐이다. 밤 독립 검증(poc_a_heldout_night.py)의 프레임 기준(앞뒤 150, 간격 60, 최소 300)에
걸려 빠졌던 세션들이다. 그중 품질·수평선 신뢰도를 통과한 3개를 참고용으로 한 번만 본다.
- 프레임: 앞뒤 EDGE_SKIP 제외, 간격 MIN_GAP 이상, 빈 프레임 제외, 세션마다 최대 N_PER_SESSION장 무작위
- 출력 frames.csv 형식은 poc_a_heldout_night.py와 같다(frame_id, session, group, frame_idx). group = "short_new"
- 이 frames.csv를 poc_a_horizon_roi.py --src로 넘겨 운영안 설정(cut15·pc)으로 평가한다
주의: 프레임 간격이 1 s라 같은 세션 안의 프레임은 서로 비슷하다. 표본이 작아 참고용으로만 쓴다.

실행 (heat-pipe/ 에서, E: 연결 필요):
  ../heat/Scripts/python.exe scripts/experiments/poc_temperature/poc_a_short_frames.py --out results/poc_A_short_frames_20261230
"""
import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PROJECT_ROOT))
import scripts.experiments.poc_temperature.poc_c_extract as X  # noqa: E402
from scripts.experiments.poc_temperature.poc_a_heldout_night import FRAME_BYTES, read_frame  # noqa: E402

SEED = 20261230
SESSIONS = ("20260813_235733", "20260814_000614", "20260817_004304")  # 품질·수평선 통과, 탐지 평가 미사용
EDGE_SKIP = 30
MIN_GAP = 30
N_PER_SESSION = 30


def pick(session: str, rng: np.random.Generator) -> list[int]:
    p = X.raw_path(session, ".att")
    n = (p.stat().st_size - 8) // FRAME_BYTES
    picked: list[int] = []
    for c in rng.permutation(np.arange(EDGE_SKIP, max(EDGE_SKIP, n - EDGE_SKIP))):
        if any(abs(int(c) - t) < MIN_GAP for t in picked) or X.is_blank(read_frame(p, int(c))):
            continue
        picked.append(int(c))
        if len(picked) >= N_PER_SESSION:
            break
    return sorted(picked)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=False)
    rng = np.random.default_rng(SEED)
    rows = [dict(session=s, group="short_new", frame_idx=i) for s in SESSIONS for i in pick(s, rng)]
    fr = pd.DataFrame(rows)
    fr.insert(0, "frame_id", np.arange(len(fr)))
    fr.to_csv(out / "frames.csv", index=False)
    cfg = dict(created=time.strftime("%Y-%m-%d"), seed=SEED, sessions=SESSIONS, edge_skip=EDGE_SKIP, min_gap=MIN_GAP,
               n_per_session=N_PER_SESSION)
    (out / "config.json").write_text(json.dumps(cfg, indent=1), encoding="utf-8")
    print(fr.groupby("session").size().to_string())
    print(f"frames {len(fr)} -> {out}")


if __name__ == "__main__":
    main()
