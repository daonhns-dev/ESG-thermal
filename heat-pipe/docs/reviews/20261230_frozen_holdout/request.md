# Codex 요청 (2026-12-30) · 종류: 검토

역할: 검토자. 코드와 문서를 고치지 않는다. `docs/reviews/20261230_frozen_holdout/review.md`(한국어)만 쓰고, 임시 파일은 `results/` 아래에만 둔다.

## 대상
- 새 스크립트 `scripts/experiments/poc_temperature/poc_a_short_frames.py`: 짧은 미사용 밤 3세션에서 프레임을 고른다.
- 문서 `docs/POC_FROZEN_CONFIG_20261230.md`, `docs/EVAL_SET_LOG.md`, `../AGENTS.md`의 평가셋 규칙 변경분.
- 결과 `results/poc_A_short_frames_20261230/`, `results/poc_A_horizon_roi_20261230_short_new/`.
  - 실행: `POC_HFOV_DEG=27.17 POC_D_CUTS=15,20,30 poc_a_horizon_roi.py --src results/poc_A_short_frames_20261230 --horizon results/poc_H_horizon_20261228_v2/horizon_sessions.csv`

## 확인할 것
1. 세 세션(20260813_235733, 20260814_000614, 20260817_004304)이 정말 탐지 평가(`results/poc_A*/frames.csv`, `poc_A_synthetic*`)에 쓰인 적이 없는지. 품질·수평선 검사(`results/poc_session_flags_20261230/session_flags.csv`)를 통과했는지.
2. 문서 수치를 저장 CSV로 다시 계산한다.
   - 1 m·2℃ cut15·pc det1 0.72, top-3 0.95
   - 세션별 0.97 / 0.46 / 1.00
   - none 0.61, raw 0.52
   - cut15 = fixed
3. `poc_a_horizon_roi.py`가 그룹 이름 `short_new`를 문제없이 처리했는지. 화면 출력의 그룹 표는 비어 있었다.
4. 세션별 임계값이 비주입 8~28장으로 정해지는 것을 문서가 충분히 밝혔는지. 다른 해석이 있으면 적는다.
5. 동결 문서의 동결 시점 수치가 `results/poc_A_horizon_roi_20261230_hf1430/`과 맞는지.
   - det1 0.85 / 0.79 / 1.00
   - top-3 0.93 / 0.90 / 0.92

남은 문제는 file:line과 재현 방법으로 적고, 끝에 한 줄 판정을 쓴다.
