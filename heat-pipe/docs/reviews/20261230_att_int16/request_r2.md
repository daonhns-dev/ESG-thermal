# Codex 요청 2차 (2026-12-30) · 종류: 검토

역할: 검토자. 코드와 문서를 고치지 않는다. `docs/reviews/20261230_att_int16/review_r2.md`(한국어)만 쓰고, 임시 파일은 `results/` 아래에만 둔다.

1차 `review.md`의 지적 3건이 제대로 반영됐는지 확인한다.
1. `scripts/build_rgb_thermal_dataset.py`: `thermal/`에 int16이 아닌 기존 `.npy`가 있으면 저장 전에 멈춘다.
2. `scripts/experiments/poc_temperature/poc_a_synthetic.py`: clean 프레임에 영하 픽셀(int16 음수, 또는 uint16 ≥ 32768)이 있으면 멈춘다.
3. `scripts/render_thermal_video.py:8` 안내 문구.

남은 문제나 새 문제는 file:line과 재현 방법으로 적고, 끝에 한 줄 판정을 쓴다.
