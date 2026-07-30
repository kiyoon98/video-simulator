# Docker 엣지 배포

이 구성은 `linux/amd64`와 `linux/arm64`에서 사용할 수 있는 Alpine 기반 기본
이미지와 Debian slim 기반 OCR 이미지입니다. 컨테이너는 비루트 사용자로
실행되고, HLS.js를 이미지에 포함하므로
브라우저 재생 시 외부 CDN에 접근할 필요가 없습니다.

기본 `edge-core` 이미지는 저장 공간을 줄이기 위해 OCR을 제외하고 영상을
재인코딩하지 않습니다. 현재 기본 아카이브의 H.264 영상은 스트림 복사 방식으로
HLS를 만들 수 있어 엣지 장비의 CPU 사용량을 줄일 수 있습니다. 위치 OCR까지
필요한 경우 Debian 기반 `edge-ocr` 타깃을 별도로 빌드합니다.

## 1. 이미지 빌드

```bash
docker build -t video-simulator:edge .
```

현재 장비와 다른 아키텍처의 이미지를 레지스트리에 함께 올리려면 Buildx를
사용합니다.

```bash
docker buildx build \
  --platform linux/amd64,linux/arm64 \
  -t REGISTRY/video-simulator:edge \
  --push .
```

### OCR 포함 이미지

`위치 보기` 기능이 필요한 장비에서는 OCR 의존성이 포함된 타깃을 빌드합니다.

```bash
docker build \
  --target edge-ocr \
  -t video-simulator:edge-ocr .
```

기본 `edge-core` 이미지는 HLS 생성, 카메라 선택, 시간 이동과 배속 기능을
지원하지만 `위치 보기`를 누르면 OCR 모듈이 없다는 오류가 표시됩니다.

## 2. 제한된 자원으로 실행

```bash
docker run -d \
  --name video-simulator \
  --restart unless-stopped \
  --init \
  --read-only \
  --tmpfs /tmp:rw,noexec,nosuid,size=256m,mode=1777 \
  --cap-drop ALL \
  --security-opt no-new-privileges \
  --pids-limit 128 \
  --cpus 2 \
  --memory 512m \
  -p 8081:8081 \
  video-simulator:edge
```

접속 주소:

```text
http://장비-IP:8081/
```

임시 HLS 세그먼트와 FFmpeg 연결 목록만 `/tmp`에 기록됩니다. 영구 볼륨은 필요하지
않습니다. `--read-only`와 임시 파일 시스템을 함께 사용해 컨테이너의 쓰기 범위를
제한합니다.

### Docker Compose

같은 제한이 적용된 [`compose.yaml`](compose.yaml)이 포함되어 있습니다.

```bash
docker compose up -d --build
docker compose ps
docker compose logs -f
```

종료:

```bash
docker compose down
```

## 3. 트랜스코딩이 필요한 경우

원본이 H.264가 아니거나 사용하는 플레이어가 원본 코덱을 처리하지 못한다면
`--transcode`를 추가합니다.

```bash
docker run --rm \
  --init \
  --tmpfs /tmp:rw,noexec,nosuid,size=512m,mode=1777 \
  --cpus 4 \
  --memory 1536m \
  -p 8081:8081 \
  video-simulator:edge \
  --host 0.0.0.0 --port 8081 --transcode
```

트랜스코딩은 활성 카메라마다 H.264 인코더를 실행하므로 CPU 사용량이 크게
증가합니다. 먼저 재인코딩 없는 기본 모드를 사용하고 영상이 재생되지 않을 때만
활성화하는 편이 적합합니다.

## 4. 자원 조정

| 환경 | 권장 시작값 | 조정 기준 |
| --- | --- | --- |
| `edge-core`, 스트림 복사 | 1~2 CPU, 512MB | 카메라 수와 원본 비트레이트 |
| `edge-ocr`, 스트림 복사 | 2 CPU, 1GB | OCR 실행 순간의 메모리 여유 |
| 네 카메라 트랜스코딩 | 4 CPU, 1.5GB 이상 | 입력 해상도와 실시간 인코딩 속도 |

위 값은 실행 제한의 시작점입니다. 실제 장비에서 `docker stats`로 CPU, 메모리와
PID 수를 확인한 뒤 조정합니다.

```bash
docker stats video-simulator
```

ARM64 장비에서 `lake_win` Camera 01~04를 스트림 복사로 실행한 검증 결과는 다음과
같습니다. 순간값이므로 실제 장비와 영상에 따라 달라질 수 있습니다.

| 항목 | 측정값 |
| --- | ---: |
| `edge-core` 이미지 크기 | 약 173MB |
| `edge-ocr` 이미지 크기 | 약 843MB |
| 네 카메라 메모리 | 약 85MiB |
| 네 카메라 CPU | 약 2% |
| 네 카메라 PID/스레드 | 15 |

`멈출 때까지` 모드는 긴 URL 목록을 메모리에 구성합니다. 메모리가 매우 제한된
장비에서는 필요한 시간에 맞춰 `클립 수`를 지정하는 것이 좋습니다.

## 5. 상태와 로그

컨테이너 상태:

```bash
docker inspect \
  --format '{{json .State.Health}}' \
  video-simulator
```

애플리케이션 상태:

```bash
curl http://127.0.0.1:8081/status.json
```

로그:

```bash
docker logs -f video-simulator
```

컨테이너의 헬스체크는 8081 포트의 `/status.json`을 검사합니다. 실행 포트를
변경하면 Dockerfile의 헬스체크도 같은 포트를 사용하도록 별도 이미지에서
수정하거나 실행 시 헬스체크를 재정의해야 합니다.

## 6. 네트워크

컨테이너에서 다음 주소에 접근할 수 있어야 합니다.

```text
http://10.2.10.158:8041/
```

HLS.js는 이미지에 포함되어 있으므로 런타임에 `cdn.jsdelivr.net` 접근은 필요하지
않습니다. `LAKE_AURORA`는 같은 원격 서버의 `/api/search/videos`도 사용합니다.
위치 이름 조회만 OpenStreetMap Nominatim 외부 접속을 사용하며, 이 요청이 실패해도
OCR 좌표와 내장 지도는 표시할 수 있습니다.

## 7. 로컬 영상 디렉터리 사용

로컬 파일 모드는 영상 디렉터리를 읽기 전용으로 마운트하고 컨테이너 명령의 첫
인자로 지정합니다.

```bash
docker run --rm \
  --init \
  --read-only \
  --tmpfs /tmp:rw,noexec,nosuid,size=256m,mode=1777 \
  -p 8081:8081 \
  -v /장비의/영상경로:/videos:ro \
  video-simulator:edge \
  /videos --host 0.0.0.0 --port 8081
```

로컬 파일 모드의 스트림 주소는 `http://장비-IP:8081/live.m3u8`입니다.

## 8. 이미지 구성

- 기본 기반 이미지: `python:3.12-alpine3.22`
- OCR 기반 이미지: `python:3.12-slim-bookworm`
- 미디어 처리: Alpine/Debian 배포판 패키지 FFmpeg
- 실행 사용자: UID/GID `10001`
- 서비스 포트: `8081`
- 임시 쓰기 경로: `/tmp`
- HLS.js: `1.6.16`, 빌드 중 SHA-256 검증
- 기본 명령: `python /app/simulator.py --host 0.0.0.0 --port 8081`

사용자 ID가 충돌하는 환경에서는 빌드 인자로 변경할 수 있습니다.

```bash
docker build \
  --build-arg APP_UID=2000 \
  --build-arg APP_GID=2000 \
  -t video-simulator:edge .
```
