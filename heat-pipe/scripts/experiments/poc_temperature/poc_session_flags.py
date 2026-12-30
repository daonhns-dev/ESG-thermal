"""세션 표시 묶음: 영상 품질(poc_q_quality) + 촬영 자세(poc_h_horizon v2) + 축척(poc_f_scale) → session_flags.csv.

표시 (탐지는 버리지 않고 결과에 붙인다)
- quality_bad : noisy·blur·few 중 하나 (POC_QUALITY_FILTER_20261228.md)
- horizon_low_conf : 수평선 창 < 10 또는 IQR > 45 → 고정 ROI 사용
- camera_up   : 수평선 행 > 84 (카메라 상향, 탐지 신뢰도 낮음. 밤 2℃ 탐지 0.81 vs 0.88, 낮 5℃ 0.49 vs 0.98)
- roi_top     : 운영 ROI 위쪽 행 = max(158, y_h + 96) (15 m, H·f = 1,430 → +96행). 수평선 신뢰도 낮으면 158
- hf_est      : 세션 축척 추정값(참고, 신뢰 범위 밖이면 빈칸)
실행 (heat-pipe/ 에서): ../heat/Scripts/python.exe scripts/experiments/poc_temperature/poc_session_flags.py --out results/poc_session_flags_20261230
"""
import argparse
import math
from pathlib import Path

import pandas as pd

HF = 1430.0  # 12/30 재추정(정지점 제외, poc_f_scale POC_MIN_DY 0.25~0.5 → 1,429~1,420). 12/28 값 1,540
ROI_FIXED_TOP, H = 158, 288
D_ROI = 15.0
CAM_UP_ROW = 84
HF_IQR_MAX = 800.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--horizon", default="results/poc_H_horizon_20261228_v2/horizon_sessions.csv")
    ap.add_argument("--quality", default="results/poc_Q_quality_20261228/quality_flags.csv")
    ap.add_argument("--scale", default="results/poc_F_scale_20261230_all_mindy05/scale_sessions.csv")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=False)
    hz = pd.read_csv(a.horizon)[["session", "tod", "n_windows", "y_h", "y_iqr"]]
    q = pd.read_csv(a.quality)[["session", "few", "noisy", "blur", "coarse", "quality_ok"]]
    sc = pd.read_csv(a.scale)[["session", "hf", "hf_iqr"]]
    d = hz.merge(q, on="session", how="left").merge(sc, on="session", how="left")
    d["quality_bad"] = ~d.quality_ok.fillna(False).astype(bool)
    d["horizon_low_conf"] = (d.n_windows < 10) | (d.y_iqr > 45) | d.y_h.isna()
    d["camera_up"] = ~d.horizon_low_conf & (d.y_h > CAM_UP_ROW)
    off = math.ceil(HF / D_ROI)
    d["roi_top"] = [ROI_FIXED_TOP if lc else int(min(max(ROI_FIXED_TOP, math.ceil(y + off)), H - 40))
                    for lc, y in zip(d.horizon_low_conf, d.y_h)]
    d["hf_est"] = d.hf.where(d.hf_iqr <= HF_IQR_MAX)
    cols = ["session", "tod", "y_h", "y_iqr", "roi_top", "quality_bad", "noisy", "blur", "few", "coarse",
            "horizon_low_conf", "camera_up", "hf_est"]
    d[cols].to_csv(out / "session_flags.csv", index=False)
    print(d[["quality_bad", "horizon_low_conf", "camera_up"]].sum().to_dict(), "of", len(d), "-> roi offset", off)


if __name__ == "__main__":
    main()
