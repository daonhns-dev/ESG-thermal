# Codex 요청 (2026-12-30) · 종류: 검토

역할: 검토자. 코드와 문서를 고치지 않는다. `docs/reviews/20261230_att_int16/review.md`(한국어)만 쓰고, 임시 파일은 `results/` 아래에만 둔다.

## 변경
- `datasets/att_atg_io.py`: `read_att_frame_raw`, `iter_att_frames_raw`의 dtype을 `<u2`에서 `<i2`로 바꿨다(10/29 이후 영하 픽셀 대응). docstring도 함께 고쳤다.
- `scripts/build_rgb_thermal_dataset.py`: docstring과 메타데이터 `temp_unit` 문구.

## 확인할 것
1. 이 리더를 쓰는 곳(`grep -rn att_atg_io`, `scripts/experiments/road_thermal/_att_io.py` 경유 포함)에서 uint16을 전제한 연산이 있는지. 예: 0~65535 clip, 부호 없는 뺄셈, dtype 비교, 저장 형식.
2. 8월 데이터(전부 양수)는 결과가 같은지.
3. 작성자 확인:
   - `20261029_002254` 366번 프레임: 영하 7,028 px, 최저 −7.47℃.
   - 8월·12월 프레임: `poc_c_extract.to_celsius`와 같다.
   - `pytest tests` 3건 통과.
4. `heat-pipe-service/`는 이 리더를 import하지 않는다고 봤다. grep만 하고 수정하지 않는다.

남은 문제는 file:line과 재현 방법으로 적고, 끝에 한 줄 판정을 쓴다.
