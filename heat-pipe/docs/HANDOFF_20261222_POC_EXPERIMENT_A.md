# 인수인계: 온도 이상탐지 PoC 실험 A / A-M 착수 (2026-12-22)

NCC 폴더 세션에서 정리한 내용을 ESG 폴더 세션으로 넘기기 위한 문서. 새 세션은 이 문서와 설계안부터 읽고 시작한다.

## 1. 먼저 읽을 것

1. `docs/POC_DESIGN_TEMPERATURE_ANOMALY_20261222.md` — 설계안 전체 (가설, 실험 A·A-M·B·C, 판단 기준)
2. `docs/EXPERIMENT_SUMMARY.md` §3~§5 — 8월 실데이터 시도와 보류 사유 (차량·도색 오탐, GPS 5~30m)
3. `docs/ALGORITHM_STATUS_AUDIT_2026-10-29.md` — re_testbed 4개 점수 알고리즘과 라벨 표본 50건
4. `re_testbed/README.md` — 제품 범위. **배관 결함 자동 판정·매설 위치 특정은 제품 non-goal**이므로 이 PoC는 연구 실험으로 분리해서 진행 (제품 코드 수정 금지, 결과는 별도 폴더)

## 2. 왜 다시 하는가 (12/22 NCC 쪽에서 확인한 것)

- AI-Hub 117 구축 가이드라인 v2.0: 이상 판정 기준은 전부 발열이며, 기준 영역과의 **상대 비교**(3상 비교, 케이스 대비 베어링, 좌우 편차). 수치 임계값은 없음.
- 117 hv_motor 라벨은 사실상 **촬영 세션 단위**(67세션 중 61개 단일 라벨, 세션 단위 온도 AUC 0.52). 그래서 117 라벨로 낸 결과는 온도 접근의 성패를 판정할 근거가 못 됨.
- 그 결과 NCC에서 모델 적용성 판단에 쓴 **라벨 기반 결과는 양쪽 모두 근거가 약해짐**: EfficientAD 0.957("된다"), aircon 역전·plant 0.47("안 된다").
- 라벨과 무관하게 아직 유효한 것
  - NCC §8-19: 순수 통계(배경 추정 + robust z-score) 합성 주입 민감도. Δ1℃ 0.571 … Δ10℃ 0.890, Δ20℃ 0.973. **모델 결과 아님.**
  - NCC §8-7: EfficientAD 이상맵이 온도보다 엣지를 따라감.
  - NCC §8-20: 프레임별 auto-scale 렌더에서 프레임 간 온도 정보가 사라짐. ESG는 raw ℃(.att)가 있어 입력 설계로 피할 수 있음.
- 결론: **"이상탐지 모델이 열화상 온도 이상을 잡는가"는 라벨 없이 직접 검증된 적이 없다.** ESG에서 합성 주입 양성 대조군으로 처음 검증한다. ESG는 원래 NCC 이상탐지 모델의 PoC로 시작한 프로젝트.

NCC 쪽 근거 자료 (읽기만):
- `C:\Users\USER\PycharmProjects\PythonProject\ncc\thermal\docs\task_b\EXPERIMENT_SUMMARY.md` §8-7, §8-18~§8-20
- `C:\Users\USER\PycharmProjects\PythonProject\ncc\thermal\image\results\hv_motor_relative_temp_20261222\` (재검증 결과)
- `C:\Users\USER\PycharmProjects\PythonProject\ncc\.codex_tmp\hv_motor_label_audit_20261222\REQUEST.md` (Codex 검증 요청 중)

## 3. 지금 할 일: 실험 A (CPU, 모델 없음)

목표: 실제 도로 열화상 잡음 속에서 **넓고 약한 합성 발열이 몇 ℃부터 잡히는지** 민감도 곡선을 만들고, 같은 주입 데이터를 실험 A-M(모델)에서 그대로 재사용할 수 있게 저장한다.

### 데이터
- 원본: `E:\heatpipe\dataset\<세션>\` (28개 세션, `thermal/`, `rgb/`, `metadata.json`) — 읽기 전용
- 열화상 384×288, ℃ = raw/100. 로더는 기존 `datasets/att_atg_io.py`·`build_rgb_thermal_dataset.py` 출력 형식 확인 후 사용
- 세션 분할을 처음부터 고정: 주입 평가용 세션과 (A-M) 모델 학습용 세션을 **세션 단위로 분리**하고 목록을 파일로 저장. 8/13·8/14 같은 구간 재통과 세션이 학습·평가 양쪽에 섞이지 않게 주의(같은 장소 누수)

### 주입
- 노면 ROI(`re_testbed/roi.py`의 기존 ROI 규칙 재사용)에 2D 가우시안 발열을 ℃ 단위로 더함
- delta: 0.5, 1, 2, 3, 5, 7, 10 ℃ / 폭: 노면 0.5·1·2 m 상당 px (카메라 장착 사양이 없으므로 화면 행 위치별 스케일을 근사하고, 근사 방식을 결과에 명시)
- 프레임은 의도적으로 차량·도색이 있는 것을 포함 (라벨 표본 50건: vehicle 16, road_paint 23, road_surface_hotspot 11 활용)
- 주입 전/후 프레임, 주입 중심·폭·delta를 저장 (A-M에서 재사용)

### 점수 (기준선)
- `re_testbed/algorithms.py`의 4종 전부: robust_zscore, top_hat_zscore, multiscale_top_hat, percentile_contrast
- 지표
  - paired AUC (주입 전 vs 후, 주입 영역 기준 점수)
  - 프레임 전체 오탐 수 (임계값 초과 연결 영역 수) — AUC만 보고 고르지 말 것(NCC §8-19 median91 함정)
  - 국소화 적중률 (점수맵 최대 지점이 주입 영역 안에 있는 비율)
- 산출: delta×폭×알고리즘 표, 탐지 가능 최소 ΔT, 대표 패널 이미지

### 규칙
- seed 고정·기록. 결과는 `results/poc_A_synthetic_<날짜>/` 같은 새 폴더. 기존 결과 덮어쓰기 금지
- 새 스크립트는 연구 실험 위치(`scripts/experiments/` 하위)에 두고 제품 경로(`re_testbed`)는 import만
- Python: `C:\Users\USER\PycharmProjects\PythonProject\esg\heat\Scripts\python.exe`, 작업 디렉터리 `heat-pipe`

## 4. 다음: 실험 A-M (GPU, 착수 전 승인 필요)

- ESG 정상 노면 프레임(학습용 세션)으로 EfficientAD-M, AE(spatial latent) 학습 — 기존 `scripts/train_efficientad.py`, `scripts/train.py` 인프라 사용
- 입력 3종: 고정 스케일 렌더 / 배경 잔차 / (대조) 프레임별 auto-scale
- 실험 A 주입 데이터로 같은 3개 지표를 계산해 z-score 기준선과 비교
- 판단: 모델 ≥ 기준선 + 국소화 적중 → 적용 가능 / AUC만 높고 국소화 틀림 → 장면 novelty, 스크리닝용 / 모델 < 기준선 → 통계 방식 유지
- 착수 전에 사용할 세션, 프레임 수, iteration, 예상 시간·디스크를 정리해서 확인받을 것

## 5. 별도로 남은 일

- 실제 이상 시 지표 ΔT(문헌·발주처 자료) 조사 — 실험 A 결과와 비교할 기준
- 차량 장착 사양(카메라 높이·각도·초점거리) 요청 — 폭 px 근사 정확도에 필요
- 배관 GIS 좌표 + 위치 정밀도(RTK 등) — 실험 B 전제조건
