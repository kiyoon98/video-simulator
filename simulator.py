#!/usr/bin/env python3
"""Simulate a live HLS stream from archived video files."""

from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import mimetypes
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Iterable
from urllib.parse import parse_qs, urlparse


VIDEO_EXTENSIONS = {
    ".mp4",
    ".mov",
    ".mkv",
    ".avi",
    ".m4v",
    ".webm",
    ".ts",
    ".mts",
    ".m2ts",
}

OCR_ENGINE = None
OCR_LOCK = threading.Lock()


@dataclass(frozen=True)
class StreamConfig:
    source: Path | None
    host: str
    port: int
    segment_seconds: int
    playlist_size: int
    title: str
    transcode: bool
    overlay: bool
    dry_run: bool
    archive_base_url: str
    archive_file_prefix: str
    archive_time_suffix: str
    archive_clip_minutes: int
    archive_clip_count: int


@dataclass(frozen=True)
class ArchiveConfig:
    base_url: str
    file_prefix: str
    time_suffix: str
    clip_minutes: int
    clip_count: int


def discover_videos(source: Path) -> list[Path]:
    if not source.exists():
        raise FileNotFoundError(f"source path does not exist: {source}")

    if source.is_file():
        files = [source]
    else:
        files = [
            path
            for path in source.rglob("*")
            if path.is_file() and path.suffix.lower() in VIDEO_EXTENSIONS
        ]

    return sorted(files, key=lambda path: str(path).lower())


def quote_concat_path(path: Path) -> str:
    # FFmpeg concat demuxer uses single-quoted paths; embedded quotes are escaped.
    return "file '" + str(path.resolve()).replace("'", "'\\''") + "'"


def quote_concat_url(url: str) -> str:
    return "file '" + url.replace("'", "'\\''") + "'"


def write_concat_file(videos: Iterable[Path], workdir: Path) -> Path:
    concat_file = workdir / "archive.ffconcat"
    concat_file.write_text(
        "\n".join(quote_concat_path(path) for path in videos) + "\n",
        encoding="utf-8",
    )
    return concat_file


def write_concat_urls(
    urls: Iterable[str],
    workdir: Path,
    name: str = "archive",
    first_inpoint_seconds: int = 0,
) -> Path:
    concat_file = workdir / f"{name}.ffconcat"
    lines: list[str] = []
    for index, url in enumerate(urls):
        lines.append(quote_concat_url(url))
        if index == 0 and first_inpoint_seconds > 0:
            lines.append(f"inpoint {first_inpoint_seconds}")
    concat_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return concat_file


def build_archive_url(archive: ArchiveConfig, camera: str, start: dt.datetime) -> str:
    if camera not in {"01", "02", "03", "04"}:
        raise ValueError("camera must be one of 01, 02, 03, 04")

    base = archive.base_url.rstrip("/")
    month = start.strftime("%m")
    day = start.strftime("%d")
    hour = start.strftime("%H")
    stamp = f"{start:%y%m%d_%H%M}{archive.time_suffix}"
    filename = f"{archive.file_prefix}{camera}_{stamp}.mp4"
    return f"{base}/{month}/{day}/{hour}/{filename}"


def build_archive_urls(archive: ArchiveConfig, camera: str, start: dt.datetime) -> list[str]:
    return [
        build_archive_url(archive, camera, start + dt.timedelta(minutes=archive.clip_minutes * index))
        for index in range(archive.clip_count)
    ]


def build_source_frame_command(archive: ArchiveConfig, camera: str, timestamp: dt.datetime) -> list[str]:
    clip_start = floor_to_clip_boundary(timestamp, archive.clip_minutes)
    offset_seconds = int((timestamp - clip_start).total_seconds())
    source_url = build_archive_url(archive, camera, clip_start)
    return [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        str(offset_seconds),
        "-i",
        source_url,
        "-frames:v",
        "1",
        "-vf",
        "crop=iw:ih*0.22:0:0,scale=1800:-1",
        "-f",
        "image2pipe",
        "-vcodec",
        "png",
        "pipe:1",
    ]


def extract_source_frame(archive: ArchiveConfig, camera: str, timestamp: dt.datetime) -> bytes:
    require_ffmpeg()
    command = build_source_frame_command(archive, camera, timestamp)
    result = subprocess.run(command, capture_output=True, timeout=25, check=False)
    if result.returncode != 0:
        error = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(error or "failed to extract source frame")
    if not result.stdout:
        raise RuntimeError("source frame was empty")
    return result.stdout


def get_ocr_engine():
    global OCR_ENGINE
    if OCR_ENGINE is None:
        from rapidocr_onnxruntime import RapidOCR

        OCR_ENGINE = RapidOCR()
    return OCR_ENGINE


def normalize_degrees(value: str, limit: int) -> int | None:
    while len(value) > 1 and int(value) > limit:
        value = value[1:]
    number = int(value)
    if number > limit:
        return None
    return number


def dms_to_decimal(degrees: int, minutes: int, seconds: float, direction: str) -> float:
    value = degrees + (minutes / 60) + (seconds / 3600)
    return -value if direction.upper() in {"S", "W"} else value


def parse_coordinate_text(text: str) -> dict[str, object] | None:
    cleaned = (
        text.replace(" ", "")
        .replace("_", "")
        .replace("O", "0")
        .replace("o", "0")
        .replace(",", ".")
        .replace("°", "d")
    )

    lat_match = re.search(r"(\d{1,3})d(\d{2})['’]?(\d{2}(?:\.\d+)?)\"?([NS])", cleaned, re.I)
    if not lat_match:
        return None
    lat_degrees = normalize_degrees(lat_match.group(1), 90)
    if lat_degrees is None:
        return None
    lat = dms_to_decimal(
        lat_degrees,
        int(lat_match.group(2)),
        float(lat_match.group(3)),
        lat_match.group(4),
    )

    tail = cleaned[lat_match.end() :]
    lon_match = re.search(r"(\d{3})(\d{2})d(\d{2})['’]?(\d{2}(?:\.\d+)?)\"?([EW])", tail, re.I)
    if lon_match:
        lon_degrees_text = lon_match.group(1)
        lon_minutes = int(lon_match.group(2))
        lon_seconds = float(lon_match.group(4))
        lon_direction = lon_match.group(5)
    else:
        lon_match = re.search(r"(\d{3})d(\d{2})['’]?(\d{2}(?:\.\d+)?)\"?([EW])", tail, re.I)
        if not lon_match:
            return None
        lon_degrees_text = lon_match.group(1)
        lon_minutes = int(lon_match.group(2))
        lon_seconds = float(lon_match.group(3))
        lon_direction = lon_match.group(4)

    lon_degrees = normalize_degrees(lon_degrees_text, 180)
    if lon_degrees is None:
        return None
    lon = dms_to_decimal(lon_degrees, lon_minutes, lon_seconds, lon_direction)
    return {"lat": lat, "lon": lon, "raw": text.strip()}


def ocr_source_frame(image_bytes: bytes) -> str:
    import cv2
    import numpy as np

    array = np.frombuffer(image_bytes, dtype=np.uint8)
    image = cv2.imdecode(array, cv2.IMREAD_COLOR)
    if image is None:
        raise RuntimeError("failed to decode source frame")
    with OCR_LOCK:
        result, _elapsed = get_ocr_engine()(image)
    return " ".join(item[1] for item in result or [])


def read_source_location(
    archive: ArchiveConfig,
    timestamp: dt.datetime,
    camera_order: Iterable[str] = ("04", "01", "02", "03"),
) -> dict[str, object]:
    last_text = ""
    for camera in camera_order:
        frame = extract_source_frame(archive, camera, timestamp)
        text = ocr_source_frame(frame)
        last_text = text or last_text
        coordinate = parse_coordinate_text(text)
        if coordinate:
            return {
                "camera": camera,
                "lat": coordinate["lat"],
                "lon": coordinate["lon"],
                "raw": coordinate["raw"],
                "timestamp": timestamp.isoformat(timespec="seconds"),
            }
    raise RuntimeError(f"source coordinates not found: {last_text}")


def parse_archive_start(date_value: str, time_value: str, clip_minutes: int) -> dt.datetime:
    start = dt.datetime.strptime(f"{date_value} {time_value}", "%Y-%m-%d %H:%M")
    if start.minute % clip_minutes != 0:
        raise ValueError(f"time must align to a {clip_minutes}-minute boundary")
    return start


def parse_archive_timestamp(value: str) -> dt.datetime:
    for pattern in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return dt.datetime.strptime(value, pattern)
        except ValueError:
            pass
    raise ValueError("timestamp must use YYYY-MM-DDTHH:MM:SS")


def floor_to_clip_boundary(value: dt.datetime, clip_minutes: int) -> dt.datetime:
    minute = value.minute - (value.minute % clip_minutes)
    return value.replace(minute=minute, second=0, microsecond=0)


def build_ffmpeg_command(
    config: StreamConfig,
    concat_file: Path,
    output_dir: Path,
    stream_id: str = "",
) -> list[str]:
    name = f"live_{stream_id}" if stream_id else "live"
    segment_name = f"segment_{stream_id}_%06d.ts" if stream_id else "segment_%06d.ts"
    playlist = output_dir / f"{name}.m3u8"
    segment_pattern = output_dir / segment_name

    command = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "warning",
        "-re",
    ]

    if config.source is not None:
        command.extend(["-stream_loop", "-1"])

    command.extend(
        [
        "-f",
        "concat",
        "-safe",
        "0",
        "-protocol_whitelist",
        "file,http,https,tcp,tls,crypto",
        ]
    )

    command.extend(
        [
        "-i",
        str(concat_file),
        ]
    )

    if config.overlay:
        drawtext = (
            "drawtext=text='%{localtime\\:%Y-%m-%d %H\\\\\\:%M\\\\\\:%S} "
            "KST':x=24:y=24:fontsize=28:fontcolor=white:"
            "box=1:boxcolor=black@0.45:boxborderw=8"
        )
        command.extend(["-vf", drawtext])

    if config.transcode or config.overlay:
        command.extend(
            [
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-tune",
                "zerolatency",
                "-force_key_frames",
                f"expr:gte(t,n_forced*{config.segment_seconds})",
                "-sc_threshold",
                "0",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "128k",
            ]
        )
    else:
        command.extend(["-c", "copy"])

    command.extend(
        [
            "-f",
            "hls",
            "-hls_time",
            str(config.segment_seconds),
            "-hls_list_size",
            str(config.playlist_size),
            "-hls_flags",
            "delete_segments+omit_endlist+program_date_time",
            "-hls_segment_filename",
            str(segment_pattern),
            str(playlist),
        ]
    )
    return command


def render_index(title: str, archive_enabled: bool, archive: ArchiveConfig | None = None) -> str:
    safe_title = html.escape(title)
    controls = ""
    if archive_enabled:
        clip_minutes = archive.clip_minutes if archive else 5
        hour_options = "\n".join(
            f'            <option value="{hour:02d}"{" selected" if hour == 5 else ""}>{hour:02d}</option>'
            for hour in range(24)
        )
        minute_options = "\n".join(
            f'            <option value="{minute:02d}"{" selected" if minute == 0 else ""}>{minute:02d}</option>'
            for minute in range(0, 60, clip_minutes)
        )
        controls = f"""
      <form id="controls" class="controls">
        <label><span>날짜</span><input id="date" name="date" type="date" value="2026-03-08" required></label>
        <label><span>시</span>
          <select id="hour" name="hour">
{hour_options}
          </select>
        </label>
        <label><span>분</span>
          <select id="minute" name="minute">
{minute_options}
          </select>
        </label>
        <button id="start" type="submit">4개 스트림 시작</button>
      </form>
"""
    players = "\n".join(
        f"""
      <section class="panel">
        <div class="panel-head">
          <strong>Camera {camera}</strong>
          <span id="status-{camera}">대기 중</span>
        </div>
        <video id="video-{camera}" controls autoplay muted playsinline crossorigin="anonymous"></video>
      </section>
"""
        for camera in ("01", "02", "03", "04")
    )
    return f"""<!doctype html>
<html lang="ko">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{safe_title}</title>
  <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/leaflet@1.9.4/dist/leaflet.css">
  <style>
    :root {{
      color-scheme: dark;
      font-family: Inter, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      background: #101418;
      color: #eef2f4;
    }}
    body {{
      margin: 0;
      min-height: 100vh;
      display: grid;
      grid-template-rows: auto 1fr auto;
    }}
    header, footer {{
      padding: 16px 20px;
      background: #182027;
      border-color: #2b363f;
    }}
    header {{ border-bottom: 1px solid #2b363f; }}
    footer {{ border-top: 1px solid #2b363f; color: #9fb0bc; font-size: 14px; }}
    h1 {{ margin: 0; font-size: 18px; font-weight: 650; letter-spacing: 0; }}
    main {{
      display: grid;
      place-items: center;
      padding: 20px;
    }}
    .shell {{
      width: min(1440px, 100%);
    }}
    .controls {{
      display: grid;
      grid-template-columns: repeat(4, minmax(0, max-content));
      gap: 10px;
      align-items: center;
    }}
    label {{
      display: flex;
      align-items: center;
      gap: 6px;
      color: #c9d3d9;
      font-size: 13px;
    }}
    label span {{
      white-space: nowrap;
    }}
    input, select {{
      min-width: 130px;
      min-height: 32px;
      border: 1px solid #42515c;
      border-radius: 6px;
      background: #0f1419;
      color: #eef2f4;
      padding: 6px 8px;
      font: inherit;
    }}
    .timebar {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      padding: 0 0 10px;
      color: #c9d3d9;
      font-size: 14px;
    }}
    .timebar strong {{
      color: #eef2f4;
      font-weight: 650;
    }}
    .seekbar {{
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      padding: 0 0 12px;
    }}
    .seekbar button {{
      min-width: 56px;
      padding: 6px 10px;
    }}
    .location-panel {{
      display: none;
      position: fixed;
      inset: 48px;
      z-index: 10;
      background: #12181d;
      border: 1px solid #42515c;
      box-shadow: 0 18px 60px rgba(0, 0, 0, 0.45);
    }}
    .location-panel.open {{
      display: grid;
      grid-template-rows: auto 1fr auto;
    }}
    .location-head {{
      display: flex;
      justify-content: space-between;
      gap: 12px;
      padding: 10px 12px;
      border-bottom: 1px solid #2b363f;
    }}
    .location-head strong {{
      font-size: 15px;
    }}
    .location-body {{
      display: grid;
      grid-template-columns: 1fr 320px;
      min-height: 0;
    }}
    #location-map {{
      width: 100%;
      height: 100%;
      min-height: 420px;
      background: #050607;
    }}
    .time-boundary {{
      color: #f3d37a;
      font-size: 11px;
      font-weight: 700;
      text-shadow: 0 1px 2px #000, 0 -1px 2px #000, 1px 0 2px #000, -1px 0 2px #000;
      white-space: nowrap;
    }}
    .location-info {{
      padding: 12px;
      overflow: auto;
      border-left: 1px solid #2b363f;
      color: #c9d3d9;
      font-size: 13px;
    }}
    .location-info strong {{
      color: #eef2f4;
    }}
    .location-info pre {{
      white-space: pre-wrap;
      word-break: break-word;
      color: #9fb0bc;
      font: 12px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    }}
    .grid {{
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 12px;
    }}
    .panel {{
      min-width: 0;
      background: #12181d;
      border: 1px solid #2b363f;
    }}
    .panel-head {{
      display: flex;
      justify-content: space-between;
      gap: 10px;
      padding: 8px 10px;
      color: #c9d3d9;
      font-size: 13px;
    }}
    .panel-head strong {{
      color: #eef2f4;
      font-size: 14px;
    }}
    video {{
      width: 100%;
      aspect-ratio: 16 / 9;
      background: #050607;
      display: block;
    }}
    .bar {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      padding-top: 12px;
      color: #c9d3d9;
      font-size: 14px;
    }}
    button {{
      appearance: none;
      border: 1px solid #6aa9d8;
      background: #1d6fa3;
      color: white;
      padding: 8px 12px;
      border-radius: 6px;
      font: inherit;
      cursor: pointer;
    }}
    code {{ color: #d4e8f7; }}
    @media (max-width: 720px) {{
      .controls {{ grid-template-columns: 1fr 1fr; }}
      .controls button {{ grid-column: 1 / -1; }}
      label {{ justify-content: space-between; }}
      .grid {{ grid-template-columns: 1fr; }}
      .location-panel {{ inset: 12px; }}
      .location-body {{ grid-template-columns: 1fr; }}
      .location-info {{ border-left: 0; border-top: 1px solid #2b363f; }}
    }}
  </style>
</head>
<body>
  <header><h1>{safe_title}</h1></header>
  <main>
    <div class="shell">
      <div class="timebar">
{controls}
        <span>재생 영상 시간: <strong id="playback-time">-</strong></span>
      </div>
      <div class="seekbar" aria-label="seek controls">
        <button type="button" data-seek="-604800">-1주일</button>
        <button type="button" data-seek="-86400">-1일</button>
        <button type="button" data-seek="-3600">-1시간</button>
        <button type="button" data-seek="-600">-10분</button>
        <button type="button" data-seek="-300">-5분</button>
        <button type="button" data-seek="-60">-1분</button>
        <button type="button" data-seek="-5">-5초</button>
        <button type="button" data-seek="5">+5초</button>
        <button type="button" data-seek="60">+1분</button>
        <button type="button" data-seek="300">+5분</button>
        <button type="button" data-seek="600">+10분</button>
        <button type="button" data-seek="3600">+1시간</button>
        <button type="button" data-seek="86400">+1일</button>
        <button type="button" data-seek="604800">+1주일</button>
        <button id="locate" type="button">위치 보기</button>
      </div>
      <div class="grid">
{players}
      </div>
      <div class="bar">
        <span id="status">연결 준비 중</span>
        <button id="play" type="button">재생</button>
      </div>
    </div>
  </main>
  <footer>HLS endpoints: <code>/live_01.m3u8</code> <code>/live_02.m3u8</code> <code>/live_03.m3u8</code> <code>/live_04.m3u8</code></footer>
  <script src="https://cdn.jsdelivr.net/npm/hls.js@1"></script>
  <script src="https://cdn.jsdelivr.net/npm/leaflet@1.9.4/dist/leaflet.js"></script>
  <div id="location-panel" class="location-panel" aria-live="polite">
    <div class="location-head">
      <strong>선박 위치</strong>
      <button id="close-location" type="button">닫기</button>
    </div>
    <div class="location-body">
      <div id="location-map" role="img" aria-label="ship location map"></div>
      <div class="location-info">
        <p><strong id="location-coordinates">좌표 대기 중</strong></p>
        <p id="location-name">지도 위치를 불러오지 않았습니다.</p>
        <p>노란 선: UTC 시간대 경계선(15도 간격)</p>
        <p>OCR 원문</p>
        <pre id="location-ocr"></pre>
      </div>
    </div>
  </div>
  <script>
    const status = document.getElementById('status');
    const cameras = ['01', '02', '03', '04'];
    const hlsMap = new Map();
    let simulationStart = null;
    let locating = false;
    let lastLocation = null;
    let locationMap = null;
    let vesselMarker = null;
    let boundaryLayer = null;

    function setStatus(text) {{ status.textContent = text; }}
    function setCameraStatus(camera, text) {{
      document.getElementById(`status-${{camera}}`).textContent = text;
    }}
    function formatDateTime(date) {{
      const pad = (value) => String(value).padStart(2, '0');
      return `${{date.getFullYear()}}-${{pad(date.getMonth() + 1)}}-${{pad(date.getDate())}} ${{pad(date.getHours())}}:${{pad(date.getMinutes())}}:${{pad(date.getSeconds())}}`;
    }}
    function updatePlaybackTime() {{
      if (!simulationStart) return;
      const active = cameras
        .map((camera) => document.getElementById(`video-${{camera}}`))
        .find((video) => video && Number.isFinite(video.currentTime) && video.currentTime > 0);
      if (active) {{
        document.getElementById('playback-time').textContent = formatDateTime(
          new Date(simulationStart.getTime() + active.currentTime * 1000)
        );
      }}
    }}
    function currentArchiveTime() {{
      if (!simulationStart) return null;
      const active = cameras
        .map((camera) => document.getElementById(`video-${{camera}}`))
        .find((video) => video && Number.isFinite(video.currentTime) && video.currentTime >= 0);
      const offset = active ? active.currentTime * 1000 : 0;
      return new Date(simulationStart.getTime() + offset);
    }}
    function timestampForApi(date) {{
      const pad = (value) => String(value).padStart(2, '0');
      return `${{date.getFullYear()}}-${{pad(date.getMonth() + 1)}}-${{pad(date.getDate())}}T${{pad(date.getHours())}}:${{pad(date.getMinutes())}}:${{pad(date.getSeconds())}}`;
    }}
    async function fetchSourceLocation(timestamp) {{
      const params = new URLSearchParams({{
        timestamp: timestampForApi(timestamp),
        cache: String(Date.now()),
      }});
      const response = await fetch(`/location?${{params.toString()}}`);
      if (!response.ok) {{
        let message = '원본 영상에서 위치를 읽지 못했습니다';
        try {{
          const data = await response.json();
          if (data.error) message = data.error;
        }} catch (_error) {{}}
        throw new Error(message);
      }}
      return response.json();
    }}
    async function reverseGeocode(lat, lon) {{
      try {{
        const url = `https://nominatim.openstreetmap.org/reverse?format=jsonv2&zoom=5&lat=${{lat}}&lon=${{lon}}`;
        const response = await fetch(url);
        if (!response.ok) return '해상 위치 이름을 찾지 못했습니다.';
        const data = await response.json();
        return data.display_name || data.name || '해상 위치 이름을 찾지 못했습니다.';
      }} catch (_error) {{
        return '해상 위치 이름을 불러오지 못했습니다.';
      }}
    }}
    function timeZoneLabel(boundaryLon) {{
      const offset = Math.round(boundaryLon / 15);
      if (offset === 0) return 'UTC';
      return `UTC${{offset > 0 ? '+' : ''}}${{offset}}`;
    }}
    function initLocationMap() {{
      if (locationMap) return locationMap;
      if (!window.L) throw new Error('지도 라이브러리를 불러오지 못했습니다');
      locationMap = L.map('location-map', {{
        worldCopyJump: true,
        zoomControl: true,
      }});
      L.tileLayer('https://tile.openstreetmap.org/{{z}}/{{x}}/{{y}}.png', {{
        maxZoom: 12,
        attribution: '&copy; OpenStreetMap contributors',
      }}).addTo(locationMap);
      boundaryLayer = L.layerGroup().addTo(locationMap);
      return locationMap;
    }}
    function drawTimeBoundaries(centerLat) {{
      if (!boundaryLayer) return;
      boundaryLayer.clearLayers();
      const labelLat = Math.max(-78, Math.min(78, centerLat + 3));
      for (let lon = -180; lon <= 180; lon += 15) {{
        const isDateLine = Math.abs(lon) === 180;
        const line = L.polyline(
          [[-85, lon], [85, lon]],
          {{
            color: isDateLine ? '#ffb85c' : '#f3d37a',
            weight: isDateLine ? 2 : 1,
            opacity: isDateLine ? 0.9 : 0.55,
            dashArray: isDateLine ? '6 4' : '4 6',
            interactive: false,
          }}
        );
        boundaryLayer.addLayer(line);
        if (lon > -180 && lon < 180) {{
          const label = L.divIcon({{
            className: 'time-boundary',
            html: timeZoneLabel(lon),
            iconSize: [56, 14],
            iconAnchor: [28, 7],
          }});
          boundaryLayer.addLayer(L.marker([labelLat, lon], {{ icon: label, interactive: false }}));
        }}
      }}
    }}
    function showLocation(camera, result, placeName) {{
      document.getElementById('location-panel').classList.add('open');
      const map = initLocationMap();
      setTimeout(() => map.invalidateSize(), 0);
      drawTimeBoundaries(result.lat);
      if (vesselMarker) vesselMarker.remove();
      vesselMarker = L.marker([result.lat, result.lon]).addTo(map);
      vesselMarker.bindPopup(`Camera ${{camera}}<br>${{result.lat.toFixed(6)}}, ${{result.lon.toFixed(6)}}`);
      map.setView([result.lat, result.lon], 6);
      document.getElementById('location-coordinates').textContent =
        `Camera ${{camera}}: ${{result.lat.toFixed(6)}}, ${{result.lon.toFixed(6)}}`;
      document.getElementById('location-name').textContent = placeName;
      document.getElementById('location-ocr').textContent = result.raw.trim();
    }}
    async function locateVessel() {{
      if (locating) {{
        setStatus('이미 위치 확인 중');
        return;
      }}
      locating = true;
      const locateButton = document.getElementById('locate');
      locateButton.disabled = true;
      try {{
        const timestamp = currentArchiveTime();
        if (!timestamp) {{
          setStatus('먼저 스트림을 시작하세요');
          return;
        }}
        if (lastLocation && Math.abs(timestamp.getTime() - lastLocation.timeMs) < 60000) {{
          showLocation(lastLocation.camera, lastLocation.result, lastLocation.placeName);
          setStatus('선박 위치 표시 완료');
          return;
        }}
        setStatus('서버에서 원본 좌표 확인 중');
        const result = await fetchSourceLocation(timestamp);
        const placeName = await reverseGeocode(result.lat, result.lon);
        lastLocation = {{ camera: result.camera, result, placeName, timeMs: timestamp.getTime() }};
        showLocation(result.camera, result, placeName);
        setStatus('선박 위치 표시 완료');
      }} catch (error) {{
        console.warn('location lookup failed', error);
        setStatus(error.message || '위치 확인 실패');
      }} finally {{
        locateButton.disabled = false;
        locating = false;
      }}
    }}
    setInterval(updatePlaybackTime, 500);
    updatePlaybackTime();
    async function waitForManifest(camera) {{
      for (let attempt = 0; attempt < 60; attempt += 1) {{
        const response = await fetch(`/live_${{camera}}.m3u8?probe=${{Date.now()}}`, {{ cache: 'no-store' }});
        if (response.ok) {{
          const manifest = await response.text();
          const segmentCount = manifest.split('\\n').filter((line) => line.trim().endsWith('.ts')).length;
          if (segmentCount >= 3) return true;
        }}
        await new Promise((resolve) => setTimeout(resolve, 500));
      }}
      return false;
    }}
    function attach(camera, src) {{
      const video = document.getElementById(`video-${{camera}}`);
      const existing = hlsMap.get(camera);
      if (existing) {{
        existing.destroy();
        hlsMap.delete(camera);
      }}
      if (video.canPlayType('application/vnd.apple.mpegurl')) {{
        video.src = src;
        setCameraStatus(camera, '네이티브 HLS 재생 중');
      }} else if (window.Hls && Hls.isSupported()) {{
        const hls = new Hls({{ liveSyncDurationCount: 3 }});
        hlsMap.set(camera, hls);
        hls.loadSource(src);
        hls.attachMedia(video);
        hls.on(Hls.Events.MANIFEST_PARSED, () => setCameraStatus(camera, 'HLS 스트림 수신 중'));
        hls.on(Hls.Events.ERROR, (_, data) => setCameraStatus(camera, `스트림 오류: ${{data.details}}`));
      }} else {{
        setCameraStatus(camera, '이 브라우저는 HLS 재생을 지원하지 않습니다');
      }}
    }}
    document.getElementById('play').addEventListener('click', () => {{
      for (const camera of cameras) document.getElementById(`video-${{camera}}`).play();
    }});
    document.getElementById('locate').addEventListener('click', locateVessel);
    document.getElementById('close-location').addEventListener('click', () => {{
      document.getElementById('location-panel').classList.remove('open');
    }});
    async function attachReadyStreams(data, readyMessage) {{
      simulationStart = new Date(data.start);
      lastLocation = null;
      document.getElementById('playback-time').textContent = formatDateTime(simulationStart);
      setStatus('플레이리스트 생성 대기 중');
      const readiness = await Promise.all(cameras.map(async (camera) => [camera, await waitForManifest(camera)]));
      let readyCount = 0;
      for (const [camera, ready] of readiness) {{
        if (ready) {{
          readyCount += 1;
          attach(camera, `/live_${{camera}}.m3u8?ts=${{Date.now()}}`);
        }} else {{
          setCameraStatus(camera, 'HLS 플레이리스트를 찾을 수 없습니다');
        }}
      }}
      setStatus(`${{readyCount}}개 스트림 ${{readyMessage}}`);
    }}
    async function restartAt(target) {{
      setStatus('이동 중');
      for (const camera of cameras) setCameraStatus(camera, '이동 중');
      const params = new URLSearchParams({{ timestamp: timestampForApi(target) }});
      const response = await fetch(`/seek?${{params.toString()}}`);
      const data = await response.json();
      if (!response.ok) {{
        setStatus(data.error || '이동 실패');
        return;
      }}
      await attachReadyStreams(data, '이동 완료');
    }}
    for (const button of document.querySelectorAll('[data-seek]')) {{
      button.addEventListener('click', () => {{
        const current = currentArchiveTime();
        if (!current) {{
          setStatus('먼저 스트림을 시작하세요');
          return;
        }}
        restartAt(new Date(current.getTime() + Number(button.dataset.seek) * 1000));
      }});
    }}
    const controls = document.getElementById('controls');
    if (controls) {{
      controls.addEventListener('submit', async (event) => {{
        event.preventDefault();
        setStatus('4개 스트림 준비 중');
        for (const camera of cameras) setCameraStatus(camera, '준비 중');
        const params = new URLSearchParams(new FormData(controls));
        params.set('time', `${{params.get('hour')}}:${{params.get('minute')}}`);
        params.delete('hour');
        params.delete('minute');
        const response = await fetch(`/start?${{params.toString()}}`);
        const data = await response.json();
        if (!response.ok) {{
          setStatus(data.error || '스트림 시작 실패');
          return;
        }}
        await attachReadyStreams(data, '재생 준비 완료');
      }});
    }} else {{
      attach('01', '/live.m3u8');
    }}
  </script>
</body>
</html>
"""


class ArchiveStreamController:
    def __init__(self, config: StreamConfig, archive: ArchiveConfig, workdir: Path, output_dir: Path):
        self.config = config
        self.archive = archive
        self.workdir = workdir
        self.output_dir = output_dir
        self.processes: dict[str, subprocess.Popen[str]] = {}
        self.current: dict[str, object] | None = None
        self.lock = threading.Lock()

    def start(self, date_value: str, time_value: str) -> dict[str, object]:
        start = parse_archive_start(date_value, time_value, self.archive.clip_minutes)
        return self.start_at(start)

    def seek(self, timestamp: str) -> dict[str, object]:
        return self.start_at(parse_archive_timestamp(timestamp))

    def start_at(self, start: dt.datetime) -> dict[str, object]:
        clip_start = floor_to_clip_boundary(start, self.archive.clip_minutes)
        start_offset_seconds = int((start - clip_start).total_seconds())
        require_ffmpeg()
        with self.lock:
            self.stop_locked()
            for path in self.output_dir.glob("*"):
                if path.is_file():
                    path.unlink()
            streams: dict[str, dict[str, object]] = {}
            for camera in ("01", "02", "03", "04"):
                urls = build_archive_urls(self.archive, camera, clip_start)
                concat_file = write_concat_urls(urls, self.workdir, f"archive_{camera}", start_offset_seconds)
                command = build_ffmpeg_command(
                    self.config,
                    concat_file,
                    self.output_dir,
                    camera,
                )
                self.processes[camera] = subprocess.Popen(command, text=True)
                streams[camera] = {
                    "first_url": urls[0],
                    "playlist": f"/live_{camera}.m3u8",
                }
            self.current = {
                "start": start.isoformat(timespec="seconds"),
                "clip_start": clip_start.isoformat(timespec="seconds"),
                "start_offset_seconds": start_offset_seconds,
                "cameras": ["01", "02", "03", "04"],
                "streams": streams,
                "clip_count": self.archive.clip_count,
                "started_at": time.time(),
            }
            return dict(self.current)

    def stop_locked(self) -> None:
        for process in self.processes.values():
            if process.poll() is None:
                process.terminate()
        for process in self.processes.values():
            if process.poll() is None:
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
        self.processes = {}

    def stop(self) -> None:
        with self.lock:
            self.stop_locked()

    def status(self) -> dict[str, object]:
        with self.lock:
            processes = self.processes
            return {
                "mode": "archive",
                "current": self.current,
                "ffmpeg_running": any(process.poll() is None for process in processes.values()),
                "ffmpeg": {
                    camera: {
                        "running": process.poll() is None,
                        "returncode": process.poll(),
                    }
                    for camera, process in processes.items()
                },
            }


class StreamHandler(SimpleHTTPRequestHandler):
    server_version = "ArchiveStreamHTTP/1.0"

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        super().end_headers()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path in {"/", "/index.html"}:
            body = render_index(
                self.server.title,  # type: ignore[attr-defined]
                self.server.archive_enabled,  # type: ignore[attr-defined]
                self.server.archive_config,  # type: ignore[attr-defined]
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if parsed.path == "/start":
            query = parse_qs(parsed.query)
            try:
                result = self.server.controller.start(  # type: ignore[attr-defined]
                    query.get("date", [""])[0],
                    query.get("time", [""])[0],
                )
                body = json.dumps(result, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
            except Exception as exc:
                body = json.dumps({"error": str(exc)}, ensure_ascii=False).encode("utf-8")
                self.send_response(400)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if parsed.path == "/seek":
            query = parse_qs(parsed.query)
            try:
                result = self.server.controller.seek(  # type: ignore[attr-defined]
                    query.get("timestamp", [""])[0],
                )
                body = json.dumps(result, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
            except Exception as exc:
                body = json.dumps({"error": str(exc)}, ensure_ascii=False).encode("utf-8")
                self.send_response(400)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if parsed.path == "/source-frame":
            query = parse_qs(parsed.query)
            try:
                body = extract_source_frame(
                    self.server.archive_config,  # type: ignore[attr-defined]
                    query.get("camera", [""])[0],
                    parse_archive_timestamp(query.get("timestamp", [""])[0]),
                )
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
            except Exception as exc:
                body = json.dumps({"error": str(exc)}, ensure_ascii=False).encode("utf-8")
                self.send_response(400)
                self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if parsed.path == "/location":
            query = parse_qs(parsed.query)
            try:
                result = read_source_location(
                    self.server.archive_config,  # type: ignore[attr-defined]
                    parse_archive_timestamp(query.get("timestamp", [""])[0]),
                )
                body = json.dumps(result, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
            except Exception as exc:
                body = json.dumps({"error": str(exc)}, ensure_ascii=False).encode("utf-8")
                self.send_response(400)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if parsed.path == "/status.json":
            body = json.dumps(self.server.status(), ensure_ascii=False).encode("utf-8")  # type: ignore[attr-defined]
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        return super().do_GET()

    def guess_type(self, path: str) -> str:
        if path.endswith(".m3u8"):
            return "application/vnd.apple.mpegurl"
        if path.endswith(".ts"):
            return "video/mp2t"
        return mimetypes.guess_type(path)[0] or "application/octet-stream"


class StreamServer(ThreadingHTTPServer):
    def __init__(
        self,
        address: tuple[str, int],
        directory: Path,
        title: str,
        process: subprocess.Popen[str] | None = None,
        controller: ArchiveStreamController | None = None,
        archive_config: ArchiveConfig | None = None,
    ):
        handler = lambda *args, **kwargs: StreamHandler(*args, directory=str(directory), **kwargs)
        super().__init__(address, handler)
        self.title = title
        self.started_at = time.time()
        self.process = process
        self.controller = controller
        self.archive_enabled = controller is not None
        self.archive_config = archive_config

    def status(self) -> dict[str, object]:
        if self.controller:
            data = self.controller.status()
            data["title"] = self.title
            data["uptime_seconds"] = round(time.time() - self.started_at, 3)
            return data
        return {
            "title": self.title,
            "uptime_seconds": round(time.time() - self.started_at, 3),
            "mode": "local",
            "ffmpeg_running": self.process is not None and self.process.poll() is None,
            "ffmpeg_returncode": None if self.process is None else self.process.poll(),
        }


def require_ffmpeg() -> None:
    if shutil.which("ffmpeg") is None:
        raise RuntimeError(
            "ffmpeg is required. Install it with `sudo apt install ffmpeg`, "
            "`brew install ffmpeg`, or run this command again with `--dry-run`."
        )


def run(config: StreamConfig) -> int:
    if config.source is None:
        archive = ArchiveConfig(
            base_url=config.archive_base_url,
            file_prefix=config.archive_file_prefix,
            time_suffix=config.archive_time_suffix,
            clip_minutes=config.archive_clip_minutes,
            clip_count=config.archive_clip_count,
        )
        return run_archive(config, archive)

    videos = discover_videos(config.source)
    if not videos:
        extensions = ", ".join(sorted(VIDEO_EXTENSIONS))
        raise RuntimeError(f"no video files found under {config.source} ({extensions})")

    with tempfile.TemporaryDirectory(prefix="archive-live-") as temp:
        workdir = Path(temp)
        output_dir = workdir / "hls"
        output_dir.mkdir()
        concat_file = write_concat_file(videos, workdir)
        command = build_ffmpeg_command(config, concat_file, output_dir)

        if config.dry_run:
            print("Discovered videos:")
            for path in videos:
                print(f"  {path}")
            print("\nFFmpeg command:")
            print(" ".join(command))
            return 0

        require_ffmpeg()
        process = subprocess.Popen(command, text=True)
        server = StreamServer((config.host, config.port), output_dir, config.title, process)

        def stop(signum: int, _frame: object) -> None:
            print(f"\nreceived signal {signum}; stopping")
            server.shutdown()

        signal.signal(signal.SIGINT, stop)
        signal.signal(signal.SIGTERM, stop)

        url_host = "127.0.0.1" if config.host in {"0.0.0.0", "::"} else config.host
        print(f"stream page: http://{url_host}:{config.port}/")
        print(f"hls url:     http://{url_host}:{config.port}/live.m3u8")
        print(f"source:      {config.source}")
        print(f"videos:      {len(videos)}")

        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            while process.poll() is None:
                time.sleep(0.5)
            print(f"ffmpeg exited with code {process.returncode}", file=sys.stderr)
            return process.returncode or 0
        finally:
            server.shutdown()
            server.server_close()
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()

    return 0


def run_archive(config: StreamConfig, archive: ArchiveConfig) -> int:
    if config.dry_run:
        start = dt.datetime(2026, 1, 1, 0, 30)
        urls = build_archive_urls(archive, "02", start)[:4]
        print("Sample archive URLs:")
        for url in urls:
            print(f"  {url}")
        return 0

    with tempfile.TemporaryDirectory(prefix="archive-live-") as temp:
        workdir = Path(temp)
        output_dir = workdir / "hls"
        output_dir.mkdir()
        controller = ArchiveStreamController(config, archive, workdir, output_dir)
        server = StreamServer(
            (config.host, config.port),
            output_dir,
            config.title,
            controller=controller,
            archive_config=archive,
        )
        stopped = threading.Event()

        def stop(signum: int, _frame: object) -> None:
            print(f"\nreceived signal {signum}; stopping")
            stopped.set()

        signal.signal(signal.SIGINT, stop)
        signal.signal(signal.SIGTERM, stop)

        url_host = "127.0.0.1" if config.host in {"0.0.0.0", "::"} else config.host
        print(f"stream page: http://{url_host}:{config.port}/")
        print(f"hls urls:    http://{url_host}:{config.port}/live_01.m3u8 ... live_04.m3u8")
        print(f"archive:     {archive.base_url}")
        print("select a date and time in the web UI to start all four cameras")

        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            while not stopped.is_set():
                time.sleep(0.25)
        finally:
            server.shutdown()
            controller.stop()
            server.server_close()

    return 0


def parse_args(argv: list[str]) -> StreamConfig:
    parser = argparse.ArgumentParser(
        description="Simulate a real-time HLS stream from archived fishing-vessel footage."
    )
    parser.add_argument("source", nargs="?", type=Path, help="Optional local video file or directory")
    parser.add_argument("--host", default="127.0.0.1", help="HTTP bind address")
    parser.add_argument("--port", type=int, default=8081, help="HTTP port")
    parser.add_argument("--segment-seconds", type=int, default=2, help="HLS segment duration")
    parser.add_argument("--playlist-size", type=int, default=6, help="Number of live playlist segments")
    parser.add_argument("--title", default="원양어선 조업 라이브 시뮬레이터", help="Web page title")
    parser.add_argument("--transcode", action="store_true", help="Transcode to browser-friendly H.264/AAC")
    parser.add_argument("--overlay", action="store_true", help="Overlay local wall-clock time on the video")
    parser.add_argument("--dry-run", action="store_true", help="Print discovered files and FFmpeg command")
    parser.add_argument(
        "--archive-base-url",
        default="http://10.2.10.158:8041/media/lake_win/2026_decrypted",
        help="Remote archive base URL, ending at the year directory",
    )
    parser.add_argument("--archive-file-prefix", default="JJR-102283_stream", help="Archive file prefix")
    parser.add_argument("--archive-time-suffix", default="16", help="Fixed seconds suffix in HHMMSS")
    parser.add_argument("--archive-clip-minutes", type=int, default=5, help="Minutes per archived clip")
    parser.add_argument("--archive-clip-count", type=int, default=288, help="Number of clips to queue per stream")
    args = parser.parse_args(argv)

    if args.segment_seconds < 1:
        parser.error("--segment-seconds must be at least 1")
    if args.playlist_size < 2:
        parser.error("--playlist-size must be at least 2")
    if args.archive_clip_minutes < 1:
        parser.error("--archive-clip-minutes must be at least 1")
    if args.archive_clip_count < 1:
        parser.error("--archive-clip-count must be at least 1")

    return StreamConfig(
        source=args.source,
        host=args.host,
        port=args.port,
        segment_seconds=args.segment_seconds,
        playlist_size=args.playlist_size,
        title=args.title,
        transcode=args.transcode,
        overlay=args.overlay,
        dry_run=args.dry_run,
        archive_base_url=args.archive_base_url,
        archive_file_prefix=args.archive_file_prefix,
        archive_time_suffix=args.archive_time_suffix,
        archive_clip_minutes=args.archive_clip_minutes,
        archive_clip_count=args.archive_clip_count,
    )


def main(argv: list[str] | None = None) -> int:
    try:
        return run(parse_args(argv or sys.argv[1:]))
    except (FileNotFoundError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
