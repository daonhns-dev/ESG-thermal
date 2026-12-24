#!/usr/bin/env bash
# PoC 실험 A-M: EfficientAD-M × 입력 3종 순차 학습 + 평가 (docs/POC_EXPERIMENT_A_M_PLAN_20261223.md §7)
# 실행 (heat-pipe/ 에서): bash scripts/experiments/poc_temperature/run_am_efficientad.sh
# 한 입력이 실패해도 다음 입력은 계속 진행한다. 상태는 results/poc_A_M_20261223_status.log
set -u
PY=../heat/Scripts/python.exe
CFG_DIR=scripts/experiments/poc_temperature/configs
STATUS=results/poc_A_M_20261223_status.log
MODES=${MODES:-"fixed residual autoscale"}

for mode in $MODES; do
  run=results/poc_A_M_20261223_efficientad_${mode}
  mkdir -p "$run"
  echo "$(date '+%F %T') [$mode] train start" | tee -a "$STATUS"
  if PYTHONUNBUFFERED=1 "$PY" scripts/train_efficientad.py --config "$CFG_DIR/efficientad_${mode}.yaml" > "$run/train.log" 2>&1; then
    echo "$(date '+%F %T') [$mode] train done" | tee -a "$STATUS"
  else
    echo "$(date '+%F %T') [$mode] train FAILED (see $run/train.log)" | tee -a "$STATUS"
    continue
  fi
  if PYTHONUNBUFFERED=1 "$PY" scripts/experiments/poc_temperature/poc_am_eval.py --mode "$mode" \
      --checkpoint "$run/checkpoints/efficientad.pth" \
      --render-config data/poc_am_20261223_v2/render_config.json \
      --run results/poc_A_synthetic_20261222 --out "$run/eval" > "$run/eval.log" 2>&1; then
    echo "$(date '+%F %T') [$mode] eval done" | tee -a "$STATUS"
  else
    echo "$(date '+%F %T') [$mode] eval FAILED (see $run/eval.log)" | tee -a "$STATUS"
  fi
done
echo "$(date '+%F %T') all done" | tee -a "$STATUS"
