# ATT int16 변경 2차 검토 · 2026-12-30

## 발견 사항

1. **중간 · 혼재된 출력 폴더에서는 보호 검사를 통과할 수 있다.** `scripts/build_rgb_thermal_dataset.py:129`–`:130`은 `glob`이 처음 반환한 파일 하나의 dtype만 확인한다. 재현은 기존 `thermal/000000.npy`를 `int16`, `thermal/000001.npy`를 구형 `uint16` 값 64789로 만들고, `glob`이 `000000.npy`를 먼저 반환하는 상태에서 같은 세션을 `--thermal-only --limit 1`로 내보내면 된다. 합성 ATT로 `process_session`을 호출했을 때 첫 파일은 `int16 -747`로 갱신됐고, 두 번째 파일은 `uint16 64789`로 남았다. 반환된 메타데이터는 `raw_int16`을 표기했다. 구형 값을 그대로 100으로 나누면 −7.47°C가 647.89°C로 해석된다.
2. **낮음 · PoC A의 영하 입력 거절 후 불완전한 출력이 남아 같은 경로에서 재시도할 수 없다.** `scripts/experiments/poc_temperature/poc_a_synthetic.py:303`–`:306`에서 CSV와 clean memmap을 먼저 만들고, `:309`–`:311`에서 영하 입력을 거절한다. 재현은 새 출력 폴더에서 선택된 첫 프레임에 `int16 -1` 또는 `uint16 32768`을 넣어 빌드한 뒤, 양수 프레임으로 바꾸고 같은 `--out`을 사용하는 것이다. 첫 실행은 영하 메시지로 종료했으며 0으로 채워진 미완성 `frames_clean_raw.npy`가 남았다. 재실행은 `:299`–`:300`에서 입력을 다시 읽기 전에 종료했다.

## 확인 결과

- 내보내기에서 기존 파일이 전부 `uint16`이면 새 프레임을 저장하기 전에 중단했고 기존 파일 바이트도 그대로였다. 빈 경로와 기존 파일이 전부 `int16`인 경로에는 `int16 -747`을 저장했다.
- PoC A 빌드에서 `int16 -1` 및 `uint16 32768`은 clean 배열에 대입하기 전에 거절했다. `int16 0` 및 `uint16 32767`은 검사를 통과해 그대로 저장됐다.
- `scripts/render_thermal_video.py:8`은 새 출력의 `raw int16`, 섭씨 환산식, 이전 생성분의 `uint16`을 안내한다.
- `../heat/Scripts/python.exe -m pytest tests -q -p no:cacheprovider --basetemp=results/review_att_int16_r2_tests` 실행 결과 **3 passed**. 첫 샌드박스 실행은 venv 기반 Python에 접근하지 못했고 승인된 실행에서 통과했다.
- `../heat/Scripts/python.exe results/review_att_int16_r2_probe.py`에서 내보내기 4개와 PoC A 입력 4개를 확인했다. 임시 스크립트의 첫 실행은 CLI에서 저장하는 메타데이터 파일을 함수 호출 단계에서 읽어 실패했다. 반환된 메타데이터를 검사하도록 수정한 뒤 전체 재현을 완료했다. 원본 데이터와 평가셋은 사용하지 않았다.
- 검토 대상 3개 파일에 대한 `git diff --check`는 통과했다.

판정 · PoC A의 영하 입력 차단과 렌더러 안내는 확인했다. 내보내기가 혼재 폴더를 통과하므로 1차 지적은 일부 미해결이다.
