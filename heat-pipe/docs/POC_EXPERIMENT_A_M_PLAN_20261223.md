# PoC 실험 A-M 실행 계획 (승인 요청용, 2026-12-23)

> **결과 (2026-12-23):** `POC_EXPERIMENT_A_M_RESULTS_20261223.md` — 세 입력 모두 ΔT 1~5℃에서 기준선보다 낮음, 통계 방식 유지. AE(M4~M6)는 생략 권장.

목적: 실험 A의 합성 주입 데이터로 EfficientAD·AE가 노면 온도 이상을 잡는지 라벨 없이 처음 검증한다. 설계는 `POC_DESIGN_TEMPERATURE_ANOMALY_20261222.md` §4 실험 A-M, 기준선은 `POC_EXPERIMENT_A_RESULTS_20261222.md`.
**학습은 아직 실행하지 않았다.** 준비 작업(입력 렌더링·config·평가 스크립트)은 끝났고 CPU 구동 확인까지 마쳤다(§7). 다른 학습 작업이 끝나면 §7 명령으로 바로 착수한다.

### 결정 사항 (2026-12-23, 변도일)
- 학습 프레임: 낮+밤 1초 간격 (선택지 A). 2026-12-24 정정: 실제 구현은 30프레임 간격이다. 실측 fps가 5~15라서 시간으로는 약 2~6초 간격이다.
- teacher: NCC ImageNet 증류본을 ESG로 복사해 사용 (`results/poc_A_M_assets/teacher/teacher_distilled_M.pth`, sha256 2dcbeec4…, NCC 납품본 TC1과 동일)
- pretraining penalty: 켬. ImageNet 서브셋은 NCC `thermal/image/data/Tiny-imagenet-200`(12만 장)을 읽기 전용으로 참조

## 1. 데이터

### 학습 (정상 노면, 세션 단위로 평가와 분리)
`results/poc_A_synthetic_20261222/session_split.json`의 `train_sessions_for_A_M` 16세션, 총 118,605 프레임 (낮 7세션 74,248 / 밤 9세션 44,357).

**빈 프레임 주의**: `20260813_090845`·`20260814_103918`·`20260814_110349`(AVI 없던 세션)는 프레임 대부분이 raw 0이다. raw 0 픽셀이 있는 프레임은 제외했다(1초 간격 표본 3,962장 중 588장 제외 → **3,374장, 낮 1,890 / 밤 1,484**). 실험 A 평가 프레임 191장에는 빈 프레임이 없음을 확인했다.

| 선택지 | 간격 | 프레임 수 (낮 / 밤) | 비고 |
|---|---|---|---|
| **A (권장)** | 30 프레임 (1초) | 약 3,950 (2,470 / 1,480) | 연속 프레임은 거의 같은 장면이라 1초 간격이면 충분. EfficientAD는 iteration 고정이라 이미지 수보다 다양성이 중요 |
| B | 15 프레임 (0.5초) | 약 7,900 | 디스크·전처리만 2배, 학습 시간은 같음(EfficientAD) |
| C | 30 프레임, 밤만 | 약 1,480 | 운영 데이터가 야간 위주라면. 낮 평가는 도메인 밖이 됨 |

- 차량·도색이 있는 프레임도 그대로 "정상"으로 쓴다(주입 발열만 이상으로 정의).
- 학습 프레임의 10%는 EfficientAD quantile 정규화용 val로 분리(기존 config `val_ratio: 0.1`).

### 평가 (실험 A와 동일)
`frames_clean_raw.npy` 191장 + `frames_injected_raw_w{0.5,1,2}m.npy` (ΔT 7 × 382곳). PNG로 저장하지 않고 평가 스크립트가 바로 렌더링한다(디스크 절약, 입력 방식만 바꿔 재사용).

## 2. 입력 3종 (℃ → 8-bit)

기존 학습 인프라(`datasets/dataset.py`)는 `data/train/normal/*.png` 8-bit 이미지를 받는다.

| 입력 | 매핑 | 8-bit 한 단계 | 목적 |
|---|---|---|---|
| ① 고정 스케일 | 학습 세션 전체 ℃의 p0.5~p99.5 범위 **27.26~48.46℃**를 0~255로 선형 매핑, 전 프레임 공통 | 약 0.08℃ | 프레임 간 온도 정보 보존 (NCC §8-20 대응) |
| ② 배경 잔차 | ℃ − gaussian(σ45) 배경, [−5, +10]℃를 0~255로 | 약 0.06℃ | 장면 구조를 지우고 국소 발열만 남김. 실험 A 기준선과 같은 배경 추정 |
| ③ 프레임별 auto-scale (대조) | 프레임마다 min~max → 0~255 | 프레임마다 다름 | 기존 방식. 프레임 간 비교 정보가 사라지는지 확인 |

- 한 단계 아래 설명: ΔT 0.5℃ 주입은 ①에서 약 6단계, ②에서 약 8단계로 남는다. ③은 프레임 최고온(차량 배기 등)이 범위를 잡아서 1~3단계까지 눌릴 수 있다.
- 384×288 전체 프레임을 256×256으로 리사이즈(가로 1.5배, 세로 1.125배 축소). 0.5 m 폭 블롭 σx 15.6 px → 약 10 px로, PDN 수용영역(33 px) 안에 들어간다.
- 점수맵은 384×288로 되돌린 뒤 노면 ROI(행 158~287)에서만 평가한다(기준선과 같은 영역).

## 3. 모델과 학습 설정

| 실행 | 모델 | 설정 | 예상 시간 |
|---|---|---|---|
| M1~M3 | EfficientAD-M × 입력 3종 | 기존 `config_efficientad.yaml` 그대로(70k iteration, batch 1, 논문 스펙). teacher는 NCC ImageNet 증류본 복사 사용 | 각 약 3시간 (NCC 동일 설정 기록) → 약 9시간 |
| M4~M6 | AE(ConvAutoEncoder, VAE) × 입력 3종 | 기존 `config_ae.yaml`, early stopping 25 | 각 1~3시간 추정 (데이터 약 4k장, 기록 없음) → 3~9시간 |

- **권장 순서**: M1~M3 먼저(약 9시간). 결과가 기준선보다 확실히 낮으면 M4~M6은 생략하거나 ②만 실행.
- GPU: 로컬 RTX 4070 Laptop 8GB로 가능(EfficientAD batch 1). 다른 학습과 동시 실행은 하지 않는다.
- seed 42 고정(기존 config), 실행마다 `results/poc_A_M_<날짜>_<모델>_<입력>/` 새 폴더.

### 주의할 점
- `teacher_feat_norm`은 NCC 캐시를 재사용하지 않고 입력마다 새로 계산한다(입력 분포가 달라서).
- EfficientAD의 AE 브랜치 증강(밝기·대비·채도 ±20%, 논문 Algorithm 1)은 그대로 둔다. 다만 고정 스케일 입력에서는 이 증강이 "같은 픽셀값 = 같은 온도" 관계를 흔든다. 결과 해석 시 고려.
- 체크포인트의 `score_alpha`는 학습 기본값 0.5(local:global = 1:1)다. 기존 config의 0.3은 117 데이터에서 고른 값이라 쓰지 않는다. 평가에서 `--map local_map`/`global_map`으로 브랜치별로도 볼 수 있다.

## 4. 디스크

| 항목 | 크기 |
|---|---|
| 학습 PNG (384×288 8-bit, 3,374장 × 입력 3종, 실측) | 약 0.4 GB |
| 체크포인트 (EfficientAD-M 약 100MB, AE 약 50MB) × 6 | 약 1 GB |
| 평가 점수맵 (조건별 요약만 저장, 맵 전체는 저장 안 함) | 수십 MB |
| 합계 | 약 2~3 GB (C: 여유 219 GB) |

## 5. 평가와 판단

실험 A와 같은 지표·같은 표본으로 기준선(robust_zscore σ45·σ90)과 나란히 비교한다.

- 점수: AUC(마스크 내 최대값), 국소화(노면 ROI argmax), 낮/밤·노면 여부별(`site_surface_labels_20261223.csv`)
- **오탐은 같은 조건에서 비교**: 모델 맵은 z 단위가 아니라서 임계값 3을 쓸 수 없다. 비주입 평가 프레임에서 프레임당 오탐이 기준선(robust_zscore σ45 = 2.2개)과 같아지도록 모델별 임계값을 정하고, 그때의 탐지율을 비교한다.
- 넓은 발열에서 AUC 지표가 불리한 문제(실험 A §2.2)는 Codex 검토 결과에 따라 지표를 보완할 수 있다.

판단 (설계안 그대로):
- 모델 ≥ 기준선이고 국소화도 맞음 → 모델 적용 가능. 실험 C에 모델 점수 사용
- AUC만 높고 국소화가 틀림 → 장면 novelty 반응(NCC §8-7). 스크리닝용만
- 모델 < 기준선 → 온도 이상에는 통계 방식 유지

## 6. 준비 작업 (완료, 2026-12-23)

| 항목 | 위치 | 확인 |
|---|---|---|
| 입력 렌더링 + 학습 PNG | `scripts/experiments/poc_temperature/poc_am_inputs.py` → `data/poc_am_20261223_v2/` (`render_config.json`, `train_index.csv`) | 3,374장 × 3종 |
| 학습 config 3개 | `scripts/experiments/poc_temperature/configs/efficientad_{fixed,residual,autoscale}.yaml` (기본 config에서 경로만 변경) | CPU 20 iteration 구동: teacher 로드, ImageNet 12만 장, 채널 통계, quantile 정규화, 체크포인트 저장 |
| 평가 | `scripts/experiments/poc_temperature/poc_am_eval.py` | 무작위 가중치·20 iteration 체크포인트로 각 1~2 프레임 구동 |

- `data/poc_am_20261223/`(v1)은 빈 프레임이 섞인 렌더링이라 쓰지 않는다. 삭제해도 된다(0.5 GB).

## 7. 실행 명령 (heat-pipe/ 에서, 다른 학습 종료 후)

```
# 학습 (각 약 3시간, 순차)
python scripts/train_efficientad.py --config scripts/experiments/poc_temperature/configs/efficientad_fixed.yaml
python scripts/train_efficientad.py --config scripts/experiments/poc_temperature/configs/efficientad_residual.yaml
python scripts/train_efficientad.py --config scripts/experiments/poc_temperature/configs/efficientad_autoscale.yaml

# 평가 (입력별, GPU 수 분 예상)
python scripts/experiments/poc_temperature/poc_am_eval.py --mode fixed     --checkpoint results/poc_A_M_20261223_efficientad_fixed/checkpoints/efficientad.pth     --render-config data/poc_am_20261223_v2/render_config.json     --run results/poc_A_synthetic_20261222 --out results/poc_A_M_20261223_efficientad_fixed/eval
```
