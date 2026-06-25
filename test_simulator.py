import tempfile
import unittest
from pathlib import Path

from simulator import (
    ArchiveConfig,
    StreamConfig,
    build_archive_url,
    build_ffmpeg_command,
    build_source_frame_command,
    discover_videos,
    floor_to_clip_boundary,
    parse_coordinate_text,
    parse_ocr_utc_time,
    parse_archive_timestamp,
    parse_archive_start,
    quote_concat_path,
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
        archive_base_url="http://10.2.10.158:8041/media/lake_win/2026_decrypted",
        archive_file_prefix="JJR-102283_stream",
        archive_time_suffix="16",
        archive_clip_minutes=5,
        archive_clip_count=288,
    )


class SimulatorTests(unittest.TestCase):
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
            base_url="http://10.2.10.158:8041/media/lake_win/2026_decrypted",
            file_prefix="JJR-102283_stream",
            time_suffix="16",
            clip_minutes=5,
            clip_count=288,
        )
        start = parse_archive_start("2026-01-01", "00:30", 5)

        url = build_archive_url(archive, "02", start)

        self.assertEqual(
            url,
            "http://10.2.10.158:8041/media/lake_win/2026_decrypted/01/01/00/"
            "JJR-102283_stream02_260101_003016.mp4",
        )

    def test_parse_archive_start_rejects_non_clip_boundary(self):
        with self.assertRaises(ValueError):
            parse_archive_start("2026-01-01", "00:31", 5)

    def test_timestamp_seek_can_floor_to_clip_boundary(self):
        timestamp = parse_archive_timestamp("2026-03-08T05:01:05")

        boundary = floor_to_clip_boundary(timestamp, 5)

        self.assertEqual(boundary.isoformat(), "2026-03-08T05:00:00")
        self.assertEqual(int((timestamp - boundary).total_seconds()), 65)

    def test_build_source_frame_command_reads_original_clip(self):
        archive = ArchiveConfig(
            base_url="http://10.2.10.158:8041/media/lake_win/2026_decrypted",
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
            "http://10.2.10.158:8041/media/lake_win/2026_decrypted/03/08/05/"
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


if __name__ == "__main__":
    unittest.main()
