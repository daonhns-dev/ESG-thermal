# experiments — ESG 열수송관 실험 스크립트

전부 `heat-pipe/`에서 실행: `python scripts/experiments/<name>.py ...`

경과와 결론은 [`../../docs/EXPERIMENT_SUMMARY.md`](../../docs/EXPERIMENT_SUMMARY.md) 참고.

## 형태 휴리스틱 (합성 데이터 검증용)

| 스크립트 | 목적 |
|----------|------|
| `heat_pipe_shape_heuristic.py` | 국소 열원의 edge sharpness/circularity 계산 (핵심 함수, 다른 스크립트에서 재사용) |
| `heat_pipe_shape_sweep.py` | 반경/강도(delta) 스윕으로 형태 구분이 유효한 범위 검증 |

## 실측 데이터(협력업체 `.att`/`.atg`/`.avi`) 파이프라인

`../build_rgb_thermal_dataset.py`로 세션 데이터셋을 만든 뒤 순서대로:

| 스크립트 | 목적 | 입력 → 출력 |
|----------|------|------|
| `analyze_session.py --session <이름>` | 세션 하나: (1) 도로면 ROI 내 국소 열원 후보 탐지 → (2) 프레임 간 추적으로 동행 차량(다른 패턴) vs 고정 지면 이상(다가가며 커지다 하단 이탈) 구분. `--skip-detect`/`--skip-track`으로 단계별 재실행 가능 | `thermal/*.npy` → `candidates.csv` → `tracks.csv` |
| `gps_tools.py match` | 여러 세션(=여러 날짜 통과분)을 GPS 기준으로 묶어 반복 통과 비교 | 전체 세션 `metadata.json`+`candidates.csv`(+`tracks.csv`) → `gps_bin_timeline.csv` |
| `gps_tools.py review` | GPS bin별 세션 간 프레임을 이미지로 렌더링 (육안 검토용) | `gps_bin_timeline.csv` → `gps_bin_review/*.png` |
| `gps_tools.py kml` | 세션 GPS 궤적을 Google Earth/My Maps용 KML로 내보내기 | `metadata.json` → `gps_tracks.kml` |

공용 함수(`imwrite_unicode`, `colorize`)는 `../../utils/thermal_viz.py`에 있음 — Windows 한글 경로 `cv2.imwrite` 버그 우회 + JET 컬러맵 변환.

현재 결론: 위 파이프라인으로 찾은 후보는 전부 차량 등 도로 위 다른 물체로 확인됨 — 배관 매설 경로 좌표 없이는 신뢰성 있는 검증이 어려움. 자세한 내용은 `EXPERIMENT_SUMMARY.md` 참고.

## 온도 이상탐지 PoC (2026-12-22~, 연구 실험 — 제품 코드 아님)

`poc_temperature/` — 설계 `docs/POC_DESIGN_TEMPERATURE_ANOMALY_20261222.md`, 결과 `docs/POC_EXPERIMENT_A_RESULTS_20261222.md`

| 스크립트 | 목적 | 출력 |
|----------|------|------|
| `make_session_split.py` | 평가/학습 세션 분할 (GPS 50 m 근접 세션은 학습 제외) | `results/poc_A_synthetic_<날짜>/session_split.json` |
| `poc_a_synthetic.py` | 실험 A: 노면 ROI 가우시안 발열 주입 + re_testbed 점수 4종 지표 (`--summary-only`로 요약만 재생성) | 주입 프레임 `.npy`, `summary_by_condition.csv` 등 |
| `poc_a_plots.py` | 민감도 곡선·대표 패널 | `sensitivity_curves.png`, `panel_w1m_d*.png` |
| `poc_a_road_mask.py` | 주입 위치 노면 여부(수동 판정표 `site_surface_labels_20261223.csv`)별 재집계 | `<결과>/road_mask_20261223/summary_by_surface.csv` |
| `poc_a_topk.py` | 실험 A 재평가: 점수맵 봉우리 후보 top-1/3/5 적중, 낮·밤별 오탐 예산 FROC (Codex 권고) | `results/poc_A_topk_<날짜>_v2/` |
| `poc_a_heldout_night.py` | 실험 A 임계값 독립 검증: 다른 밤 세션 49개(8월·10~12월, int16)에 같은 합성 발열·고정 임계값 적용 | `results/poc_A_heldout_night_<날짜>/` |
| `poc_a_edge_suppress.py` | 경계 오탐 줄이기 1차: 중앙값 배경·국소 MAD 정규화 vs 기준선(같은 독립 검증 프레임) | `results/poc_A_edge_suppress_<날짜>/` |
| `poc_a_thin_penalty.py` | 경계 오탐 줄이기 2차: 후보 봉우리 모양(길이/폭 비)으로 가는 구조 감점, 8월 밤 선택·10~12월 밤 확인 | `results/poc_A_thin_penalty_<날짜>/` |
| `poc_a_thin_penalty_a.py` | 가는 구조 감점을 실험 A 원래 표본(낮·밤, 노면 판정 v2)에 적용 | `results/poc_A_thin_penalty_A_<날짜>/` |
| `poc_a_roimode.py` | 실험 A 보완: 제품 기본 `roi` 모드(노면 3·4분할, 칸마다 배경·MAD) vs `road` 모드, top-k·칸 기준 top-1·FROC | `results/poc_A_roimode_<날짜>_v2/` |
| `poc_am_inputs.py` | A-M 입력 렌더링(고정 스케일·배경 잔차·auto-scale) + 학습 PNG, 빈 프레임(raw 0) 제외 | `data/poc_am_<날짜>_v2/` |
| `poc_am_eval.py` | 학습된 EfficientAD를 실험 A 주입 데이터에 적용, 기준선과 같은 오탐 수로 임계값 맞춰 비교 | `<run>/eval/summary_by_condition.csv` |
| `poc_am_compare.py` | A-M 모델 결과를 기준선(robust_zscore σ45)과 낮/밤·노면 여부별로 나란히 집계 | `<run>/<eval>/compare_vs_robust_zscore/summary_by_surface.csv` |
| `run_am_efficientad.sh` | A-M EfficientAD 입력 3종 순차 학습 + 평가 | `results/poc_A_M_<날짜>_efficientad_<입력>/` |
| `configs/efficientad_*.yaml` | A-M 학습 config (기본 config에서 경로만 변경) | — |
| `poc_at_temporal.py` | 실험 A-T: 점수맵을 노면 좌표(BEV)로 옮겨 t0±4 프레임 누적, 자차 이동은 시간평균 제거 후 NCC 탐색 | `results/poc_AT_temporal_<날짜>/` |
| `poc_at_alignment.py` | A-T 정렬 편향 점검: LoFTR 독립 이동량으로 주입 궤적과 누적 이동 분리(교차 실험) | `results/poc_AT_alignment_<날짜>/` |
| `poc_c_inventory.py` | 실험 C 준비: 원본 .atg 전체에서 같은 방향 반복 통과 쌍 집계, 빈 프레임 세션 표시 | `results/poc_C_repeat_<날짜>/inventory/` |
| `poc_c_extract.py` | 실험 C0-a: 반복 통과 쌍의 대상(B t0±4)·정합 후보(A) 프레임을 원본 .att에서 골라 압축 저장 | `data/poc_c_<날짜>/` |
| `poc_c_register.py` | 실험 C0-b: 전체 화면 저주파 선별 + ECC homography 2단계 정합, 세션 FPN 제거, 육안 검수 시트 | `results/poc_C_repeat_<날짜>/register_*/` |
| `poc_c_register_loftr.py` | 실험 C0-b(LoFTR): kornia LoFTR + MAGSAC homography + 노면 ECC 다듬기 | `results/poc_C_repeat_<날짜>/register_loftr_*/` |
| `poc_c_segment.py` | 실험 C-seg: 25 m 구간 노면 띠 온도의 통과 간 재현성(잔차 σ, 반분 σ, 상관) | `results/poc_C_repeat_<날짜>/segment_*/` |
| `poc_c_segment_inject.py` | 실험 C-seg 주입: 밤 25 m 구간에 띠 모양 합성 발열, 쌍·여러 밤 기준선 탐지율 | `results/poc_C_repeat_<날짜>/segment_inject_*/` |
