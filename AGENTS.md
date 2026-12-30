# ESG 열수송관 열화상 이상탐지

공통 규칙은 전역 지침(~/.codex/AGENTS.md)을 따른다. 이 파일에는 이 프로젝트에만 적용되는 규칙만 적는다.

경로는 모두 레포 루트(`esg/`) 기준이다.

## 목적과 범위

- 지역난방 열수송관 위 도로를 차량으로 찍은 열화상(.att, ℃)에서 온도 이상(누수 의심 발열)을 찾는 PoC.
- 작업 위치는 `heat-pipe/`다. PoC 실험 코드는 `heat-pipe/scripts/experiments/poc_temperature/`, 문서는 `heat-pipe/docs/POC_*.md`.
- 실제 누수 사례가 아직 없어 성능은 합성 발열로만 잰다.

## 금지·표시 규칙

- **`heat-pipe-service/`(VTI)는 수정하지 않는다.** 읽기와 점검도 요청이 있을 때만 한다.
- PoC 실험은 `heat-pipe/re_testbed/` 제품 코드를 고치지 않는다. 결과는 별도 폴더에 둔다(`heat-pipe/docs/HANDOFF_20261222_POC_EXPERIMENT_A.md` §1). `re_testbed` 기본값 변경은 사용자 결정 뒤에만 한다.
- **성능 수치(det1, top-k 등)에는 "합성 기준"(합성 발열 기준)이라고 적는다.** 문서, 보고, Notion 모두 같다.
- 원본 `E:\heatpipe\2026MMDD\*.att/.atg`는 읽기만 한다.
- 발주처 요청 회신(카메라 사양, 누수 위치 등)을 전제로 설계하지 않는다. 지금까지 지켜진 적이 없다.

## 환경과 실행

- Python: 루트의 `heat/` venv(`heat/Scripts/python.exe`).
- 원본 데이터: `E:` 드라이브 연결이 필요하다.
- PoC 스크립트는 **`heat-pipe/` 폴더에서** 실행한다. 스크립트 안의 기본 경로(`results/...`)가 `heat-pipe/` 기준이다.
  ```
  cd heat-pipe
  ../heat/Scripts/python.exe scripts/experiments/poc_temperature/<script>.py --out results/<실험>_<YYYYMMDD>_<설명>
  ```
- 테스트도 **`heat-pipe/` 폴더에서** 실행한다: `../heat/Scripts/python.exe -m pytest tests -q`
- 실험 스크립트의 환경변수 기본값은 옛 결과 재현용(HFOV 50°, ROI cut10, 감점 raw)이다. 현재 운영안으로 돌릴 때는 `POC_HFOV_DEG=27.17 POC_ROI=cut15 POC_THIN=pc`(밤 `poc_a_horizon_roi.py`는 `POC_D_CUTS=15,20,30`도)를 준다.
- 결과 폴더 `heat-pipe/results/`는 git에 올라가지 않는다(`.gitignore`). 남길 결론은 `heat-pipe/docs/`에 쓴다.

## 현재 기하·기본값 (12/30 기준)

| 항목 | 값 | 근거 문서 |
|---|---|---|
| H·f (장착 높이 × 초점거리) | **≈ 1,430** | `heat-pipe/docs/POC_SCALE_HFOV_20261228.md` §3-1, 코드 `heat-pipe/scripts/experiments/poc_temperature/poc_session_flags.py` `HF` |
| 장착 높이 H | **1.8 m (미확인 가정)**. 차로 폭 추정은 중앙값 1.75 m지만 신뢰가 낮다. H 1.5~2.2 m에서 운영안 탐지율 ±0.02 | `heat-pipe/docs/POC_MOUNT_HEIGHT_20261230.md` |
| f, HFOV | f ≈ 794 px, HFOV ≈ 27.2°(`POC_HFOV_DEG=27.17`). H·f / H로 계산한 값이라 H 가정에 따라 바뀐다 | `heat-pipe/docs/POC_SCALE_HFOV_20261228.md` §3-1 |
| ROI 위쪽 | 15 m 행: max(158, y_h + 96). y_h는 세션별 수평선 | `heat-pipe/docs/POC_SCALE_HFOV_20261228.md` §3-1, `heat-pipe/docs/POC_HORIZON_ESTIMATION_20261228.md` |
| 가는 구조 감점 | 낮·밤 모두 원근 보정(pc). raw는 쓰지 않는다 | `heat-pipe/docs/POC_SCALE_HFOV_20261228.md` §2~3, `heat-pipe/docs/POC_DAY_PENALTY_20261228.md` |
| 경계 날카로움 | sharp ≥ 0.15면 표시만 하고 감점하지 않는다 | `heat-pipe/docs/POC_PAINT_EDGE_PENALTY_20261228.md` §4-1 |
| 점수 모드 | `road`(노면 ROI 전체 배경). `heat-pipe/re_testbed/configs/default.yaml`은 아직 `roi`이고, 바꿀지는 사용자 결정 대기 | `heat-pipe/docs/POC_EXPERIMENT_A_ROIMODE_20261224.md` |
| 임계값 | 세션별, 프레임당 오탐 1개 예산(det1) | `heat-pipe/docs/POC_EXPERIMENT_A_HELDOUT_NIGHT_20261224.md` |
| .att 읽기 | int16 / 100 ℃(`poc_c_extract.to_celsius`). 공용 리더 `heat-pipe/datasets/att_atg_io.py`는 아직 uint16 | `heat-pipe/docs/POC_EXPERIMENT_C_DESIGN_20261224.md` §10 |
| 운영안 전체 | 위 값을 묶은 초안 | `heat-pipe/docs/POC_OPERATION_PLAN_DRAFT_20261224.md` |

**H·f가 12/28 기록(1,540)과 다른 이유:** 12/28 추정에는 LK 광류 추적이 실패해 거의 움직이지 않은 노면 점(고른 노면, 저대비)이 섞여 있었다. 이 점들이 영상 전진량을 줄여 H·f를 크게 만들었다. 특히 11/25~12/01 세션은 2,867까지 나왔다. 12/30에는 세로 이동 0.25 px 미만 점을 빼고 다시 추정해 1,429가 나왔고, 1,430으로 쓴다. 기준을 0.25~1.0 px로 바꾸면 ±2.6% 안에서 움직인다.

## 평가셋 규칙

- 밤:
  - 선택 `aug_night`(8월 39세션). 방법과 파라미터는 여기서만 고른다.
  - 확인 `tb_night`(10~12월 실증 10세션).
  - 참고 `ref_A`(기준 세션 1개, 새 프레임).
  - 근거: `heat-pipe/docs/POC_EXPERIMENT_A_HELDOUT_NIGHT_20261224.md`.
- 낮:
  - 선택 8/12~14 5세션.
  - 확인 8/15~17 3세션.
  - 참고 2세션.
  - 근거: `heat-pipe/docs/POC_DAY_PENALTY_20261228.md`.
- **확인 세트를 본 횟수와 날짜를 `heat-pipe/docs/EVAL_SET_LOG.md`에 기록한다.** 확인 세트 결과가 나오는 실행을 할 때마다 한 줄씩 더한다.
- **확인 세트를 여러 번 본 뒤의 수치는 낙관적이라고 밝힌다.** 보고와 문서에 "확인 세트 n회째"를 적는다.
- **최종 판단은 아직 쓰지 않은 새 세션으로 한다.** 12/30에 설정을 동결했다. 새 데이터를 어떻게 다루는지는 `heat-pipe/docs/POC_FROZEN_CONFIG_20261230.md` §2를 따른다.

## 리뷰·요청 파일

- 요청서와 리뷰는 `heat-pipe/docs/reviews/<YYYYMMDD>_<주제>/`에 둔다. 파일 이름은 `request.md`, `review.md`, 2차는 `request_r2.md`, `review_r2.md`다.
- 임시 파일(Codex 실행 로그, 재계산 스크립트, 중간 산출물)은 `heat-pipe/results/`에 둔다.
- 요청서 맨 위에 **종류(검토 / 구현)**를 적는다.
  - 검토 요청: Codex는 리뷰 파일과 `heat-pipe/results/` 아래 임시 파일만 쓴다.
  - 구현 요청: **수정해도 되는 파일 목록**을 적는다. 목록 밖의 파일은 고치지 않는다.
- `codex exec`는 stdin을 닫고 실행한다(`< /dev/null`). 닫지 않으면 입력 대기로 멈춘다. 실행은 `heat-pipe/` 폴더에서 한다.
  ```
  cd heat-pipe
  codex exec -s workspace-write -C "$(pwd)" "Read docs/reviews/<YYYYMMDD>_<주제>/request.md and do exactly what it says." < /dev/null > results/codex_<주제>_<YYYYMMDD>.log 2>&1
  ```
