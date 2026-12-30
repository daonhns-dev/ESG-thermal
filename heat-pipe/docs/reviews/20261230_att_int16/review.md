# ATT int16 변경 검토 · 2026-12-30

## 발견 사항

1. **중간 · 기존 출력 경로에 일부만 재추출하면 세션 안에 두 dtype이 섞인다.** `scripts/build_rgb_thermal_dataset.py:148`은 이번 실행에서 선택된 프레임만 저장하고, `scripts/build_rgb_thermal_dataset.py:176`과 `:247`은 세션 메타데이터를 `raw_int16`으로 기록한다. `re_testbed/algorithm_compare.py:35`는 남아 있는 구형 `uint16` 파일도 로드해 `:38`에서 그대로 섭씨로 환산한다. 재현은 영하 픽셀이 있는 구형 출력의 같은 세션에 `--limit 1`로 재추출하면 된다. `results/` 아래 합성 ATT로 재현한 결과, 새 `000000.npy`는 `int16 -747`, 남은 `000001.npy`는 `uint16 64789`였다. 메타데이터는 `raw_int16`을 표기하지만 두 번째 파일의 해당 픽셀은 −7.47°C 대신 647.89°C가 된다. 새 출력 경로에서는 `int16 -747`과 메타데이터가 일치했다.
2. **낮음 · PoC A의 합성 발열 경로는 음수 입력을 보존하지 않는다.** `scripts/experiments/poc_temperature/poc_a_synthetic.py:306`–`:308`의 `uint16` memmap에 `int16 -747` 배열을 넣으면 `64789`가 된다. 해당 값에 1°C를 더하는 `:93`–`:96`의 `inject_raw`는 `64889`를 반환한다. 같은 함수에 signed 배열을 바로 넘기면 하한 0으로 잘린다. 현재 지정된 8월 세션에서는 이 문제의 조건이 발생하지 않는다. 음수 픽셀이 있는 내보내기 데이터를 이 경로에 추가할 때 영향이 있다.
3. **낮음 · 렌더러의 안내 문구가 이전 dtype을 표기한다.** `scripts/render_thermal_video.py:8`에서 `thermal/*.npy`를 `raw uint16`으로 안내한다. 새 경로에 한 프레임을 내보내 `np.load(...).dtype`을 확인하면 `int16`이다.

## 확인 결과

- `git diff -- datasets/att_atg_io.py scripts/build_rgb_thermal_dataset.py`와 `rg`로 공용 리더 및 `road_thermal/_att_io.py` 경유 호출을 추적했다. 프레임 렌더링과 road thermal 시각화는 백분위수와 실수 연산을 사용한다. Motion sync는 축소 뒤 `float32`로 변환해 뺄셈을 수행한다. QC는 0 여부를 확인하며 PoC C는 `int16`으로 해석한 뒤 섭씨로 변환한다. 공용 리더 직접 호출에서 `uint16` dtype 비교나 부호 없는 뺄셈에 의존하는 실행 경로는 발견하지 못했다.
- 프로젝트 venv에서 `git show HEAD:heat-pipe/datasets/att_atg_io.py`로 읽은 변경 전 리더와 현재 리더를 비교했다. 8월 14세션에서 첫·중간·마지막 42프레임의 raw 숫자, 섭씨 배열, motion sync의 축소·중앙값 보정 결과가 모두 같았다. raw dtype은 `uint16`에서 `int16`으로 바뀌었다. 8월 전체 프레임은 스캔하지 않았다.
- `20261029_002254`의 0-based 인덱스 366에서 영하 7,028픽셀, 최저 −7.47°C를 확인했다. 단건·스트리밍·`road_thermal` 래퍼의 반환 배열이 일치했다. 변경 전 unsigned 해석의 해당 프레임 최고값은 655.34°C였다.
- `poc_c_extract.to_celsius`에 변경 전·후 raw 배열을 각각 넣어 공용 섭씨 리더와 픽셀 단위로 비교했다. 8월 표본 42개, 10월 지정 프레임, 12월 2세션 표본 6개에서 모두 일치했다. 12월 표본 6개에는 영하 픽셀이 없었다. 원본은 읽기 전용으로 접근했고 탐지 평가는 실행하지 않았다.
- `../heat/Scripts/python.exe -m pytest tests -q -p no:cacheprovider --basetemp=results/review_att_int16_venv` → **3 passed**. `../heat/Scripts/python.exe -m pytest scripts/experiments/road_thermal -q -p no:cacheprovider --basetemp=results/review_att_int16_road` → **19 passed**. 최초 샌드박스 실행에서는 venv의 기반 Python 접근이 막혔고, Anaconda 대체 실행은 `torchvision`이 없어 수집에 실패했다. 승인된 프로젝트 venv 실행에서 위 결과를 확인했다.
- `heat-pipe-service/`는 `rg` 검색으로만 확인했다. `datasets.att_atg_io`의 코드 import는 발견되지 않았다. 이름이 같은 함수는 자체 `heatpipe_service.analysis.io` 경로에서 사용하며, 공용 리더 경로는 마이그레이션 문서에만 나온다.

판정 · 공용 리더와 새 경로의 내보내기는 검증을 통과했다. 기존 출력 경로를 재사용하는 경우 dtype 혼재 문제를 해결해야 한다.
