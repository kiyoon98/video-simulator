import datetime as dt
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from simulator import (
    ARCHIVE_SOURCE_PRESETS,
    ArchiveConfig,
    StreamConfig,
    archive_config_from_query,
    archive_config_to_dict,
    build_archive_url,
    build_ffmpeg_command,
    build_source_frame_command,
    discover_videos,
    floor_to_clip_boundary,
    normalize_camera_ids,
    parse_coordinate_text,
    parse_ocr_utc_time,
    parse_archive_timestamp,
    parse_archive_start,
    quote_concat_path,
    render_index,
    resolve_indexed_archive_timestamps,
    resolve_transport_source,
    write_concat_urls,
)


def make_config(source=Path("archive")):
    return StreamConfig(
        source=source,
        host="127.0.0.1",
        port=8081,
        segment_seconds=2,
        playlist_size=6,
        title="test",
        transcode=True,
        overlay=False,
        dry_run=False,
        archive_base_url="http://10.2.10.158:8041/media/em_data/lake_win",
        archive_file_prefix="JJR-102283_stream",
        archive_time_suffix="16",
        archive_clip_minutes=5,
        archive_clip_count=288,
    )


class SimulatorTests(unittest.TestCase):
    def test_normalize_camera_ids_preserves_camera_order_and_allows_none_selected(self):
        self.assertEqual(normalize_camera_ids(["04", "02"]), ("02", "04"))
        self.assertEqual(normalize_camera_ids([]), ())
        with self.assertRaises(ValueError):
            normalize_camera_ids(["05"])

    def test_discover_videos_sorts_supported_files(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "b.MP4").write_text("", encoding="utf-8")
            (root / "a.txt").write_text("", encoding="utf-8")
            nested = root / "nested"
            nested.mkdir()
            (nested / "a.mov").write_text("", encoding="utf-8")

            names = [path.name for path in discover_videos(root)]

        self.assertEqual(names, ["b.MP4", "a.mov"])

    def test_quote_concat_path_escapes_single_quotes(self):
        path = Path("/tmp/captain's-video.mp4")

        self.assertEqual(quote_concat_path(path), "file '/tmp/captain'\\''s-video.mp4'")

    def test_build_ffmpeg_command_uses_hls_live_flags(self):
        config = make_config()

        command = build_ffmpeg_command(config, Path("/tmp/archive.ffconcat"), Path("/tmp/hls"))

        self.assertIn("-re", command)
        self.assertIn("-stream_loop", command)
        self.assertLess(command.index("-stream_loop"), command.index("-f"))
        self.assertIn("file,http,https,tcp,tls,crypto", command)
        self.assertIn("delete_segments+omit_endlist+program_date_time", command)
        self.assertIn("libx264", command)
        self.assertIn("expr:gte(t,n_forced*2)", command)
        self.assertIn("-sc_threshold", command)
        self.assertEqual(command[-1], "/tmp/hls/live.m3u8")

    def test_build_ffmpeg_command_can_name_camera_outputs(self):
        config = make_config(source=None)

        command = build_ffmpeg_command(config, Path("/tmp/archive_04.ffconcat"), Path("/tmp/hls"), "04")

        self.assertNotIn("-stream_loop", command)
        self.assertNotIn("-ss", command)
        self.assertIn("/tmp/hls/segment_04_%06d.ts", command)
        self.assertEqual(command[-1], "/tmp/hls/live_04.m3u8")

    def test_write_concat_urls_can_seek_inside_first_clip(self):
        with tempfile.TemporaryDirectory() as temp:
            concat = write_concat_urls(["http://example.test/a.mp4", "http://example.test/b.mp4"], Path(temp), "cam", 65)

            content = concat.read_text(encoding="utf-8")

        self.assertIn("file 'http://example.test/a.mp4'\ninpoint 65", content)
        self.assertIn("file 'http://example.test/b.mp4'", content)

    def test_build_archive_url_matches_remote_layout(self):
        archive = ArchiveConfig(
            base_url="http://10.2.10.158:8041/media/em_data/lake_win",
            file_prefix="JJR-102283_stream",
            time_suffix="16",
            clip_minutes=5,
            clip_count=288,
        )
        start = parse_archive_start("2026-01-01", "00:30", 5)

        url = build_archive_url(archive, "02", start)

        self.assertEqual(
            url,
            "http://10.2.10.158:8041/media/em_data/lake_win/2026_decrypted/01/01/00/"
            "JJR-102283_stream02_260101_003016.mp4",
        )

    def test_parse_archive_start_rejects_non_clip_boundary(self):
        with self.assertRaises(ValueError):
            parse_archive_start("2026-01-01", "00:31", 5)

    def test_build_archive_url_uses_selected_year_directory(self):
        archive = ArchiveConfig(
            base_url="http://10.2.10.158:8041/media/em_data/pharostar",
            file_prefix="JJR-131066_stream",
            time_suffix="45",
            clip_minutes=5,
            clip_count=288,
        )
        start = parse_archive_start("2025-12-31", "23:55", 5)

        url = build_archive_url(archive, "03", start)

        self.assertEqual(
            url,
            "http://10.2.10.158:8041/media/em_data/pharostar/2025_decrypted/12/31/23/"
            "JJR-131066_stream03_251231_235545.mp4",
        )

    def test_build_lake_aurora_url_matches_remote_layout(self):
        preset = ARCHIVE_SOURCE_PRESETS["lake_aurora"]
        archive = ArchiveConfig(
            base_url=preset["base_url"],
            file_prefix=preset["file_prefix"],
            time_suffix=preset["time_suffix"],
            clip_minutes=preset["clip_minutes"],
            clip_count=288,
            minute_offset=preset["minute_offset"],
            filename_mode=preset["filename_mode"],
        )

        url = build_archive_url(archive, "01", parse_archive_timestamp("2026-02-04T09:00:19"))

        self.assertEqual(
            url,
            "http://10.2.10.158:8041/media/em_data2/Carrier/"
            "LAKE_AURORA_20260204_20260514_decrypted/cam/2026/02/04/09/"
            "LAKE_AURORA_stream01_260204_090019.mp4",
        )

    def test_lake_aurora_uses_actual_indexed_file_times(self):
        preset = ARCHIVE_SOURCE_PRESETS["lake_aurora"]
        archive = ArchiveConfig(
            base_url=preset["base_url"],
            file_prefix=preset["file_prefix"],
            time_suffix=preset["time_suffix"],
            clip_minutes=5,
            clip_count=3,
            filename_mode="indexed",
        )
        indexed_files = {
            dt.date(2026, 2, 4): (
                dt.datetime(2026, 2, 4, 9, 0, 19),
                dt.datetime(2026, 2, 4, 9, 18, 8),
                dt.datetime(2026, 2, 4, 9, 23, 8),
            )
        }

        with patch(
            "simulator.fetch_indexed_archive_day",
            side_effect=lambda _archive, _camera, day: indexed_files.get(day, ()),
        ):
            timestamps = resolve_indexed_archive_timestamps(
                archive,
                dt.datetime(2026, 2, 4, 9, 0),
            )

        self.assertEqual(timestamps, list(indexed_files[dt.date(2026, 2, 4)]))

    def test_transport_source_resolves_fixed_previous_and_next_clips(self):
        archive = ArchiveConfig(
            base_url="http://10.2.10.158:8041/media/em_data/lake_win",
            file_prefix="JJR-102283_stream",
            time_suffix="16",
            clip_minutes=5,
            clip_count=288,
        )
        timestamp = dt.datetime(2026, 3, 1, 1, 10)

        previous = resolve_transport_source(archive, timestamp, "previous")
        following = resolve_transport_source(archive, timestamp, "next")

        self.assertEqual(previous["clip_start"], "2026-03-01T01:05:00")
        self.assertEqual(previous["position"], "end")
        self.assertIn("JJR-102283_stream04_260301_010516.mp4", previous["urls"]["04"])
        self.assertEqual(following["clip_start"], "2026-03-01T01:15:00")
        self.assertEqual(following["position"], "start")

    def test_transport_source_uses_indexed_neighbor_times(self):
        preset = ARCHIVE_SOURCE_PRESETS["lake_aurora"]
        archive = ArchiveConfig(
            base_url=preset["base_url"],
            file_prefix=preset["file_prefix"],
            time_suffix=preset["time_suffix"],
            clip_minutes=5,
            clip_count=288,
            filename_mode="indexed",
        )
        entries = (
            dt.datetime(2026, 2, 4, 9, 0, 19),
            dt.datetime(2026, 2, 4, 9, 18, 8),
            dt.datetime(2026, 2, 4, 9, 23, 8),
        )

        with patch(
            "simulator.fetch_indexed_archive_day",
            side_effect=lambda _archive, _camera, day: entries if day == dt.date(2026, 2, 4) else (),
        ):
            previous = resolve_transport_source(archive, entries[1], "previous")
            following = resolve_transport_source(archive, entries[1], "next")

        self.assertEqual(previous["clip_start"], "2026-02-04T09:00:19")
        self.assertEqual(following["clip_start"], "2026-02-04T09:23:08")

    def test_archive_unlimited_mode_serializes_without_clip_count(self):
        archive = ArchiveConfig(
            base_url="http://10.2.10.158:8041/media/em_data/seibu",
            file_prefix="JJR-151069_stream",
            time_suffix="26",
            clip_minutes=5,
            clip_count=None,
        )

        data = archive_config_to_dict(archive)

        self.assertIsNone(data["clip_count"])
        self.assertEqual(data["clip_mode"], "unlimited")

    def test_archive_config_from_query_overrides_source_fields(self):
        default = ArchiveConfig(
            base_url="http://10.2.10.158:8041/media/em_data/lake_win",
            file_prefix="JJR-102283_stream",
            time_suffix="16",
            clip_minutes=5,
            clip_count=288,
        )

        archive = archive_config_from_query(
            {
                "archive_base_url": ["https://media.example.test/archive"],
                "archive_file_prefix": ["ALT_stream"],
                "archive_time_suffix": ["07"],
                "archive_clip_minutes": ["10"],
                "archive_clip_count": ["12"],
            },
            default,
        )

        self.assertEqual(archive.base_url, "https://media.example.test/archive")
        self.assertEqual(archive.file_prefix, "ALT_stream")
        self.assertEqual(archive.time_suffix, "07")
        self.assertEqual(archive.clip_minutes, 10)
        self.assertEqual(archive.clip_count, 12)
        self.assertEqual(
            archive_config_to_dict(archive),
            {
                "base_url": "https://media.example.test/archive",
                "file_prefix": "ALT_stream",
                "time_suffix": "07",
                "clip_minutes": 10,
                "clip_count": 12,
                "clip_mode": "count",
                "minute_offset": 0,
                "filename_mode": "fixed",
            },
        )

    def test_seibu_preset_uses_three_minute_offset(self):
        default = ArchiveConfig(
            base_url="http://10.2.10.158:8041/media/em_data/lake_win",
            file_prefix="JJR-102283_stream",
            time_suffix="16",
            clip_minutes=5,
            clip_count=288,
        )

        archive = archive_config_from_query(
            {
                "archive_base_url": ["http://10.2.10.158:8041/media/em_data/seibu"],
                "archive_file_prefix": ["JJR-151069_stream"],
                "archive_time_suffix": ["26"],
                "archive_clip_minutes": ["5"],
                "archive_clip_count": ["288"],
                "archive_minute_offset": ["3"],
            },
            default,
        )
        start = parse_archive_start("2026-03-08", "05:03", archive.clip_minutes, archive.minute_offset)

        self.assertEqual(
            build_archive_url(archive, "01", start),
            "http://10.2.10.158:8041/media/em_data/seibu/2026_decrypted/03/08/05/"
            "JJR-151069_stream01_260308_050326.mp4",
        )

    def test_seibu_offset_rejects_zero_minute_boundary(self):
        with self.assertRaises(ValueError):
            parse_archive_start("2026-03-08", "05:00", 5, 3)

    def test_render_index_exposes_minute_offset_input(self):
        archive = ArchiveConfig(
            base_url="http://10.2.10.158:8041/media/em_data/pharostar",
            file_prefix="JJR-131066_stream",
            time_suffix="45",
            clip_minutes=5,
            clip_count=288,
            minute_offset=0,
        )

        body = render_index("test", True, archive)

        self.assertIn('name="archive_minute_offset"', body)
        self.assertIn("분 offset", body)
        self.assertIn('type="number"', body)
        self.assertIn('value="lake_aurora"', body)
        self.assertIn('name="archive_filename_mode"', body)

    def test_render_index_exposes_forward_and_reverse_speed_controls(self):
        archive = ArchiveConfig(
            base_url="http://10.2.10.158:8041/media/em_data/lake_win",
            file_prefix="JJR-102283_stream",
            time_suffix="16",
            clip_minutes=5,
            clip_count=288,
        )

        body = render_index("test", True, archive)

        for direction in ("-1", "1"):
            for rate in ("2", "4", "8", "16"):
                self.assertIn(f'data-direction="{direction}" data-rate="{rate}"', body)
        self.assertIn("/transport-source", body)
        self.assertIn("/transport-stop", body)
        for camera in ("01", "02", "03", "04"):
            self.assertIn(f'class="camera-toggle active" type="button" data-camera="{camera}"', body)
        self.assertIn("appendSelectedCameras(params)", body)
        self.assertIn('<script src="/static/hls.min.js"></script>', body)

    def test_archive_config_from_query_rejects_invalid_suffix(self):
        default = ArchiveConfig(
            base_url="http://example.test/archive",
            file_prefix="JJR-102283_stream",
            time_suffix="16",
            clip_minutes=5,
            clip_count=288,
        )

        with self.assertRaises(ValueError):
            archive_config_from_query({"archive_time_suffix": ["99"]}, default)

    def test_archive_config_from_query_accepts_unlimited_mode(self):
        default = ArchiveConfig(
            base_url="http://example.test/archive",
            file_prefix="JJR-102283_stream",
            time_suffix="16",
            clip_minutes=5,
            clip_count=288,
        )

        archive = archive_config_from_query({"archive_clip_mode": ["unlimited"]}, default)

        self.assertIsNone(archive.clip_count)

    def test_timestamp_seek_can_floor_to_clip_boundary(self):
        timestamp = parse_archive_timestamp("2026-03-08T05:01:05")

        boundary = floor_to_clip_boundary(timestamp, 5)

        self.assertEqual(boundary.isoformat(), "2026-03-08T05:00:00")
        self.assertEqual(int((timestamp - boundary).total_seconds()), 65)

    def test_build_source_frame_command_reads_original_clip(self):
        archive = ArchiveConfig(
            base_url="http://10.2.10.158:8041/media/em_data/lake_win",
            file_prefix="JJR-102283_stream",
            time_suffix="16",
            clip_minutes=5,
            clip_count=288,
        )
        timestamp = parse_archive_timestamp("2026-03-08T05:07:10")

        command = build_source_frame_command(archive, "04", timestamp)

        self.assertIn("-ss", command)
        self.assertEqual(command[command.index("-ss") + 1], "130")
        self.assertIn(
            "http://10.2.10.158:8041/media/em_data/lake_win/2026_decrypted/03/08/05/"
            "JJR-102283_stream04_260308_050516.mp4",
            command,
        )
        self.assertIn("crop=iw:ih*0.22:0:0,scale=1800:-1", command)

    def test_parse_coordinate_text_handles_merged_overlay_ocr(self):
        text = "LAKE_WINS04122d5231.8N17256d2428.8E2026-03-0805:09:26UTC"
        coordinate = parse_coordinate_text(text)

        self.assertIsNotNone(coordinate)
        self.assertAlmostEqual(coordinate["lat"], 22.8755, places=4)
        self.assertAlmostEqual(coordinate["lon"], 172.94133333333335, places=4)
        self.assertEqual(parse_ocr_utc_time(text), "2026-03-08T05:09:26")

    def test_parse_coordinate_text_handles_missing_second_decimal(self):
        coordinate = parse_coordinate_text(
            "LAKE_WINS04122d5234.7N17256d24072E2026-03-0323:28:59UTC"
        )

        self.assertIsNotNone(coordinate)
        self.assertAlmostEqual(coordinate["lat"], 22.876305555555557, places=4)
        self.assertAlmostEqual(coordinate["lon"], 172.93533333333335, places=4)

    def test_parse_coordinate_text_handles_colon_and_extra_direction_letter(self):
        coordinate = parse_coordinate_text(
            "LAKE_WINS03122d52:45.8HN17256d2421.6E2026-03-0609:12:32UTC"
        )

        self.assertIsNotNone(coordinate)
        self.assertAlmostEqual(coordinate["lat"], 22.87938888888889, places=4)
        self.assertAlmostEqual(coordinate["lon"], 172.93933333333334, places=4)

    def test_parse_coordinate_text_handles_colon_decimal_seconds(self):
        coordinate = parse_coordinate_text(
            "LAKE_WINS04122d5245:1HN17256d24216E2026-03-0609:13:05UTC"
        )

        self.assertIsNotNone(coordinate)
        self.assertAlmostEqual(coordinate["lat"], 22.879194444444445, places=4)
        self.assertAlmostEqual(coordinate["lon"], 172.93933333333334, places=4)

    def test_parse_coordinate_text_handles_noisy_quoted_dms(self):
        coordinate = parse_coordinate_text("319d31'18.5\"N 15054d27'54.0\"E")

        self.assertIsNotNone(coordinate)
        self.assertAlmostEqual(coordinate["lat"], 31.521805555555556, places=6)
        self.assertAlmostEqual(coordinate["lon"], 150.465, places=6)


if __name__ == "__main__":
    unittest.main()
