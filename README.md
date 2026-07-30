# 원양어선 조업 영상 라이브 스트림 시뮬레이터

5분 단위로 저장된 원격 MP4 아카이브를 실시간 HLS 라이브 스트림처럼 제공합니다. 웹 화면에서 날짜와 시작 시간을 선택하면 카메라 `01`-`04` 네 개 스트림을 동시에 시작하고, 현재 플레이되고 있는 영상의 아카이브 시간을 함께 표시합니다.

기능 설명과 화면별 사용 방법, 운영 및 문제 해결 절차는 [사용자 매뉴얼](MANUAL.md)을 참고합니다. 매뉴얼에는 추후 추가할 스크린샷의 위치, 파일명과 캡처 범위도 표시되어 있습니다.

제한된 엣지 장비에 컨테이너로 배포하는 방법은 [Docker 엣지 배포 문서](DOCKER.md)를 참고합니다. 기본 이미지는 비루트 사용자, 헬스체크, 읽기 전용 실행과 CPU·메모리 제한 구성을 지원합니다.

기본 아카이브 소스는 웹 화면에서 선택합니다. 기존 세 소스는 선택한 날짜의 연도에 따라 `2025_decrypted` 또는 `2026_decrypted` 폴더가 자동으로 붙습니다. `LAKE_AURORA`는 소스 루트 뒤에 `연/월/일/시`가 붙는 별도 경로를 사용합니다.

```text
lake_win  -> http://10.2.10.158:8041/media/em_data/lake_win     / JJR-102283_stream / suffix 16 / minute 00,05,...
pharostar -> http://10.2.10.158:8041/media/em_data/pharostar    / JJR-131066_stream / suffix 45 / minute 00,05,...
seibu     -> http://10.2.10.158:8041/media/em_data/seibu        / JJR-151069_stream / suffix 26 / minute 03,08,...
LAKE_AURORA -> http://10.2.10.158:8041/media/em_data2/Carrier/LAKE_AURORA_20260204_20260514_decrypted/cam / LAKE_AURORA_stream / indexed
```

URL 형식 예시:

```text
http://10.2.10.158:8041/media/em_data/lake_win/2026_decrypted/MM/DD/HH/JJR-102283_streamCC_YYMMDD_HHMM16.mp4
http://10.2.10.158:8041/media/em_data/pharostar/2025_decrypted/MM/DD/HH/JJR-131066_streamCC_YYMMDD_HHMM45.mp4
http://10.2.10.158:8041/media/em_data2/Carrier/LAKE_AURORA_20260204_20260514_decrypted/cam/2026/02/04/09/LAKE_AURORA_stream01_260204_090019.mp4
```

## 요구 사항

- Python 3.10+
- FFmpeg
- 위치 보기 기능을 서버 OCR로 쓰려면 프로젝트의 `.venv` 환경

Ubuntu/Debian:

```bash
sudo apt install ffmpeg
```

macOS:

```bash
brew install ffmpeg
```

## 실행

```bash
.venv/bin/python simulator.py --host 0.0.0.0 --port 8081 --transcode
```

브라우저에서 `http://127.0.0.1:8081/` 을 열고 소스, 날짜와 시작 시간을 선택한 뒤 `선택 스트림 시작`을 누릅니다. 기본값은 `lake_win`, `2026-03-08 05:00`이고, 분 선택은 5분 단위입니다. 클립 수를 지정하거나 `멈출 때까지` 모드로 길게 이어갈 수 있습니다.

재생 중에는 `일시 정지`와 `재생`으로 네 개 카메라 영상을 동시에 멈추거나 다시 재생할 수 있습니다. `30초`, `1분`, `5분`, `10분`, `1시간`, `1일`, `1주일` 단위로 네 개 카메라 스트림을 동시에 앞뒤로 이동할 수도 있습니다. 이동은 선택된 아카이브 시각을 기준으로 네 개 FFmpeg 스트림을 같은 시각에서 재시작합니다.

영상 아래의 배속 컨트롤은 네 카메라에 동시에 적용됩니다. 정방향과 역방향 모두 `2x`, `4x`, `8x`, `16x`를 선택할 수 있으며, 배속 모드에서는 원격 MP4를 직접 탐색해 클립 경계에서 이전 또는 다음 파일로 자동 전환합니다. `1x`를 누르면 현재 아카이브 시각에서 HLS 라이브 스트림을 다시 시작합니다.

각 Camera 제목 왼쪽의 전원 버튼으로 스트림을 개별적으로 끄거나 켤 수 있습니다. 꺼진 카메라는 영상 요청과 FFmpeg 실행 대상에서 제외되며, 다시 켜면 현재 아카이브 시각을 기준으로 활성 카메라들이 함께 동기화됩니다. 이 선택은 일반 HLS 재생과 배속 재생 모두에 적용됩니다.

`위치 보기` 버튼은 현재 재생 시각에 해당하는 원본 MP4에서 상단 프레임을 추출한 뒤 서버에서 위도/경도와 UTC 시각 표시를 OCR로 읽고, 내장 SVG 세계 지도에 표시합니다. 지도에는 UTC 시간대 경계선, 태양 주야 경계선, 야간 음영, 태양 직하점, 배 모양 위치 마커가 함께 표시됩니다.

HLS 플레이어, 분석 파이프라인, NVR 테스트 장비에는 카메라별 URL을 넣으면 됩니다.

```text
http://127.0.0.1:8081/live_01.m3u8
http://127.0.0.1:8081/live_02.m3u8
http://127.0.0.1:8081/live_03.m3u8
http://127.0.0.1:8081/live_04.m3u8
```

## 시간 선택 규칙

아카이브 파일이 5분 단위이므로 기존 세 소스의 시작 시간은 소스별 5분 경계에 맞아야 합니다. `lake_win`, `pharostar`는 기본 offset `0`이라 `00:00`, `00:05`, `00:10`처럼 시작하고, `seibu`는 기본 offset `3`이라 `00:03`, `00:08`, `00:13`처럼 시작합니다. 웹 화면의 `분 offset` 값을 바꾸면 pharostar처럼 일부 구간의 다른 분 경계도 직접 맞출 수 있습니다. 파일명의 마지막 초 단위는 선택한 소스에 따라 `lake_win=16`, `pharostar=45`, `seibu=26`으로 바뀝니다.

`LAKE_AURORA`는 파일 시각이 `09:00:19`, `09:18:08`, `09:23:08`처럼 일정한 분 offset과 suffix만으로 계산되지 않는 구간이 있습니다. 이 소스는 원격 파일 인덱스에서 실제 파일명을 조회해 시간순으로 연결하며, 시작 분은 `00`부터 모든 분을 선택할 수 있습니다.

## 주요 옵션

```bash
python3 simulator.py \
  --archive-base-url http://10.2.10.158:8041/media/em_data/lake_win \
  --archive-file-prefix JJR-102283_stream \
  --archive-time-suffix 16 \
  --archive-clip-minutes 5 \
  --archive-clip-count 288 \
  --segment-seconds 2 \
  --playlist-size 6 \
  --transcode
```

- `--archive-base-url`: `.../media/em_data/lake_win`처럼 선박 소스 루트, 기존처럼 `.../2026_decrypted`까지 포함한 URL, 또는 `LAKE_AURORA..._decrypted/cam` 경로를 받을 수 있습니다.
- `--archive-clip-count`: 한 번 선택했을 때 FFmpeg에 넘길 5분 파일 개수입니다. 웹 화면에서는 `멈출 때까지` 모드도 선택할 수 있습니다. 기본 `288`은 24시간입니다.
- `--transcode`: 브라우저 호환성이 높은 H.264/AAC로 변환합니다. CPU를 더 씁니다.
- `--overlay`: 영상 좌상단에 현재 시간을 입힙니다. 이 옵션은 자동으로 트랜스코딩을 사용합니다.
- `--segment-seconds`: HLS 세그먼트 길이입니다. 낮을수록 지연이 줄지만 파일 갱신이 잦아집니다.
- `--playlist-size`: 라이브 플레이리스트에 유지할 세그먼트 수입니다.
- `--dry-run`: 실제 스트림을 시작하지 않고 예시 아카이브 URL을 출력합니다.

## 로컬 파일 모드

기존처럼 로컬 영상 디렉터리를 넘기면 해당 파일들을 반복 재생합니다.

```bash
python3 simulator.py /path/to/local/archive --host 0.0.0.0 --port 8081 --transcode
```

## 예비 점검

```bash
python3 simulator.py --dry-run
python3 -m unittest
```
