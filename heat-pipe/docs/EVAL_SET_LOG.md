# 확인 세트 조회 기록

규칙은 레포 루트 `AGENTS.md` "평가셋 규칙"을 따른다. 확인 세트 결과가 나오는 실행을 할 때마다 한 줄씩 더한다.

- 날짜는 결과 폴더 이름 기준이다. `poc_a_horizon_roi.py`의 config `created`는 2026-12-28로 고정돼 있어 12/30 실행에도 12/28로 찍힌다.
- 12/30 이전 기록은 `heat-pipe/results/*/config.json`에서 거꾸로 세었다.

## 요약 (2026-12-30 기준)

| 확인 세트 | 본 횟수 | 날짜별 |
|---|---|---|
| 밤 `tb_night`(10~12월 10세션) | **11회** | 12/24 3회, 12/28 4회, 12/30 4회 |
| 낮 확인(8/15~17 3세션) | **2회** | 12/28 2회 |
| 짧은 미사용 밤 3세션(참고) | **1회** | 12/30 1회. 다시 보지 않는다 |

`tb_night` 수치는 11회 본 뒤의 값이라 낙관적이다. 12/30 설정을 동결했고(`POC_FROZEN_CONFIG_20261230.md`), 최종 판단은 새로 받는 세션으로 한다.

## 실행별

| 날짜 | 결과 폴더 (`heat-pipe/results/`) | 세트 | 무엇을 골랐나 |
|---|---|---|---|
| 12/24 | `poc_A_heldout_night_20261224` | tb_night | 세션별 임계값 |
| 12/24 | `poc_A_thin_penalty_20261224` | tb_night | 가는 구조 감점 |
| 12/24 | `poc_A_edge_suppress_20261224` | tb_night | 경계 억제 |
| 12/28 | `poc_A_horizon_roi_20261228` | tb_night | 수평선 ROI |
| 12/28 | `poc_A_horizon_roi_20261228_bugwidth` | tb_night | 폭 버그 확인 |
| 12/28 | `poc_A_horizon_roi_20261228_f855` | tb_night | 보정 기하(H·f 1,540) |
| 12/28 | `poc_A_paint_20261228` | tb_night | 경계 날카로움 감점 |
| 12/28 | `poc_A_day_20261228` | 낮 확인 | 낮 감점 |
| 12/28 | `poc_A_day_20261228_f855` | 낮 확인 | 낮 보정 기하 |
| 12/30 | `poc_A_paint_20261230_f855_pc` | tb_night | sharp 감점 재확인(pc) |
| 12/30 | `poc_A_horizon_roi_20261230_h1.5` | tb_night | H 민감도 |
| 12/30 | `poc_A_horizon_roi_20261230_h2.2` | tb_night | H 민감도 |
| 12/30 | `poc_A_horizon_roi_20261230_hf1430` | tb_night | H·f 1,430 재확인 |
| 12/30 | `poc_A_horizon_roi_20261230_short_new` | 짧은 미사용 밤 3세션 | 동결 설정 참고 확인(선택 없음) |
