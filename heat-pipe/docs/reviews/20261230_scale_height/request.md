# Codex review request (2026-12-30, heat-pipe PoC)

Role: reviewer. Do NOT edit any code or docs. Write only `results/codex_review_20261230/review.md` (and scratch files inside `results/codex_review_20261230/`). Reply in Korean in the review file. Never read .env or secrets. Raw data on E: is read-only (reading is fine if mounted, but not needed).

## Goal
Review today's uncommitted experiment changes (`git diff` + untracked files below) and recompute the reported numbers from the result files.

## Files in scope
- scripts/experiments/poc_temperature/poc_f_scale.py  (new env POC_MIN_DY: drop tracked points with vertical motion < MIN_DY px; POC_FPN option, rejected)
- scripts/experiments/poc_temperature/poc_f_height.py (new: lane-line slope -> mount height H)
- scripts/experiments/poc_temperature/poc_a_paint.py  (env POC_ROI, POC_THIN=raw|pc; el_pc column)
- scripts/experiments/poc_temperature/poc_a_synthetic.py (env POC_CAM_HEIGHT_M)
- scripts/experiments/poc_temperature/poc_session_flags.py (HF 1540 -> 1430)
- docs: POC_SCALE_HFOV_20261228.md §3-1, POC_MOUNT_HEIGHT_20261230.md, POC_PAINT_EDGE_PENALTY_20261228.md §4-1, POC_OPERATION_PLAN_DRAFT_20261224.md

## Check
1. Correctness bugs: defaults must reproduce old runs (env unset); MIN_DY sign/direction (y grows downward, forward motion -> points move down); whether MIN_DY biases H*f (truncation of slow far-row points, esp. day sessions with high horizon); poc_f_height slope math (dx/dy = X/H) and peak picking; poc_a_paint passing y0/yh to shapes() so el_pc is correct.
2. Recompute from results/ (no rerun needed):
   - results/poc_F_scale_20261230_all_mindy05/scale_windows.csv: overall window median H*f (doc: 1,420) and group session medians (aug night 1,424, aug day 1,418, oct-nov 1,494, 11/25-12/01 1,547); number of sessions with hf_iqr > 800 (doc: 0).
   - results/poc_A_horizon_roi_20261230_hf1430/summary.csv: cut15/pc, width 1.0, delta 2.0 det1 per group (doc: 0.85 / 0.79 / 1.00 for aug_night / tb_night / ref_A).
   - results/poc_A_paint_20261230_f855_pc/summary.csv: width 1.0 delta 2.0 det1, lam2 0.5 s_thr off vs lam2 0.75 s_thr 0.15, by group and shape (doc table in §4-1).
   - results/poc_A_horizon_roi_20261230_h1.5 and _h2.2 summary.csv: cut15/pc det1 (doc POC_MOUNT_HEIGHT §2).
3. `python -m py_compile` on the changed scripts (use ../heat/Scripts/python.exe).

## Done
review.md with: findings (file, line, how to reproduce, severity), recomputed numbers vs doc (match / mismatch), and a one-line verdict.
