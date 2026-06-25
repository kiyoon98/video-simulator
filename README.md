# 원양어선 조업 영상 라이브 스트림 시뮬레이터

5분 단위로 저장된 원격 MP4 아카이브를 실시간 HLS 라이브 스트림처럼 제공합니다. 웹 화면에서 날짜와 시작 시간을 선택하면 카메라 `01`-`04` 네 개 스트림을 동시에 시작하고, 현재 플레이되고 있는 영상의 아카이브 시간을 함께 표시합니다.

기본 아카이브 URL 형식:

```text
http://10.2.10.158:8041/media/lake_win/2026_decrypted/MM/DD/HH/JJR-102283_streamCC_YYMMDD_HHMM16.mp4
```

예시:

```text
http://10.2.10.158:8041/media/lake_win/2026_decrypted/01/01/00/JJR-102283_stream02_260101_003016.mp4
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

브라우저에서 `http://127.0.0.1:8081/` 을 열고 날짜와 시작 시간을 선택한 뒤 `4개 스트림 시작`을 누릅니다. 기본값은 `2026-03-08 05:00`이고, 분 선택은 5분 단위입니다.

재생 중에는 `일시 정지`와 `재생`으로 네 개 카메라 영상을 동시에 멈추거나 다시 재생할 수 있습니다. `5초`, `1분`, `5분`, `10분`, `1시간`, `1일`, `1주일` 단위로 네 개 카메라 스트림을 동시에 앞뒤로 이동할 수도 있습니다. 이동은 선택된 아카이브 시각을 기준으로 네 개 FFmpeg 스트림을 같은 시각에서 재시작합니다.

`위치 보기` 버튼은 현재 재생 시각에 해당하는 원본 MP4에서 상단 프레임을 추출한 뒤 서버에서 위도/경도와 UTC 시각 표시를 OCR로 읽고, 내장 SVG 세계 지도에 표시합니다. 지도에는 UTC 시간대 경계선, 태양 주야 경계선, 야간 음영, 태양 직하점, 배 모양 위치 마커가 함께 표시됩니다.

HLS 플레이어, 분석 파이프라인, NVR 테스트 장비에는 카메라별 URL을 넣으면 됩니다.

```text
http://127.0.0.1:8081/live_01.m3u8
http://127.0.0.1:8081/live_02.m3u8
http://127.0.0.1:8081/live_03.m3u8
http://127.0.0.1:8081/live_04.m3u8
```

## 시간 선택 규칙

아카이브 파일이 5분 단위이므로 시작 시간은 `00:00`, `00:05`, `00:10`처럼 5분 경계에 맞아야 합니다. 파일명의 마지막 초 단위 `16`은 기본값으로 고정되어 있습니다.

## 주요 옵션

```bash
python3 simulator.py \
  --archive-base-url http://10.2.10.158:8041/media/lake_win/2026_decrypted \
  --archive-file-prefix JJR-102283_stream \
  --archive-time-suffix 16 \
  --archive-clip-minutes 5 \
  --archive-clip-count 288 \
  --segment-seconds 2 \
  --playlist-size 6 \
  --transcode
```

- `--archive-clip-count`: 한 번 선택했을 때 FFmpeg에 넘길 5분 파일 개수입니다. 기본 `288`은 24시간입니다.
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
