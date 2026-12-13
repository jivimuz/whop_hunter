"""Real FFmpeg video clipping engine, QC gate, and modular non-video task executor tests."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from video_clipper import VideoClippingEngine, probe_media, validate_clip_qc
from whop_hunter.config import Config
from whop_hunter.task_executors import ModularTaskExecutor


def _generate_test_source_video(output_path: Path, duration_sec: int = 24) -> Path:
    """Create a real 1280x720 H.264 + AAC test video with audible speech-band tone using FFmpeg."""
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"testsrc2=size=1280x720:rate=30:duration={duration_sec}",
        "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={duration_sec}",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k",
        str(output_path),
    ]
    subprocess.run(cmd, check=True)
    return output_path


def _generate_test_srt(output_path: Path) -> Path:
    srt_content = """1
00:00:00,500 --> 00:00:05,500
Never make this rookie mistake when scaling your creator business!

2
00:00:05,600 --> 00:00:11,500
Here is the exact secret strategy that generated 100k organic views in one week.

3
00:00:11,600 --> 00:00:17,800
Watch how pacing, framing, and crisp subtitles keep viewers watching to the end.

4
00:00:18,000 --> 00:00:23,500
Why do top clips win? Because the first three seconds hook immediately!
"""
    output_path.write_text(srt_content, encoding="utf-8")
    return output_path


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg binary required for real video clipping test")
def test_end_to_end_video_clipping_and_qc_pass(tmp_path: Path) -> None:
    source_mp4 = _generate_test_source_video(tmp_path / "source.mp4", duration_sec=24)
    srt_file = _generate_test_srt(tmp_path / "source.srt")

    cfg = Config(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "db_path": str(tmp_path / "test.db"),
                "workspace_dir": str(tmp_path / "ws"),
                "log_file": str(tmp_path / "test.log"),
            },
            "ai": {"default_provider": "heuristic"},
            "clipping": {
                "target_width": 1080,
                "target_height": 1920,
                "target_fps": 30,
                "min_clip_seconds": 12.0,
                "max_clip_seconds": 22.0,
                "target_clips_per_source": 1,
                "audio_loudness_lufs": -14.0,
                "qc": {"min_duration_sec": 8.0, "max_duration_sec": 30.0, "min_audio_mean_db": -42.0, "max_retry_attempts": 1},
            },
        }
    )

    engine = VideoClippingEngine(cfg)
    manifest = engine.produce_clips(
        source_mp4,
        tmp_path / "clips",
        transcript_path=srt_file,
        campaign_brief="Clip the strongest creator insight into a 9:16 vertical short.",
        max_clips=1,
    )

    assert manifest["passed_count"] == 1
    assert manifest["transcription_backend"] == "transcript_file"
    clip = manifest["clips"][0]
    assert clip["qc"]["passed"] is True
    assert Path(clip["file_path"]).exists()
    assert Path(clip["thumbnail_path"]).exists()
    assert Path(clip["subtitle_path"]).exists()
    assert len(clip["content_hash"]) == 64

    # Verify exported video properties via ffprobe directly
    meta = probe_media(clip["file_path"])
    assert meta["width"] == 1080
    assert meta["height"] == 1920
    assert meta["fps"] >= 29.0
    assert meta["has_audio"] is True
    assert 12.0 <= meta["duration_sec"] <= 23.0


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg binary required for QC defect test")
def test_qc_rejects_wrong_aspect_and_silent_clip(tmp_path: Path) -> None:
    bad_clip = tmp_path / "bad_landscape_silent.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=black:s=640x360:r=24:d=5",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
            "-t", "5",
            "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
            str(bad_clip),
        ],
        check=True,
    )
    qc = validate_clip_qc(bad_clip, expected_width=1080, expected_height=1920, min_duration_sec=8.0)
    assert qc.passed is False
    assert any("Resolution mismatch" in d for d in qc.defects)
    assert any("Duration" in d for d in qc.defects)
    assert any("Audio too quiet" in d for d in qc.defects)


def test_modular_non_video_executors_and_honest_unsupported(tmp_path: Path) -> None:
    cfg = Config({"storage": {"data_dir": str(tmp_path)}, "ai": {"default_provider": "heuristic"}})
    executor = ModularTaskExecutor(cfg)

    camp = {
        "name": "Brand Growth Launch",
        "creator": "Acme Studio",
        "category": "SaaS",
        "description": "Create promotional assets for our creator launch.",
        "required_platforms": ["x", "linkedin"],
    }

    # Graphic design produces real 1280x720 PNG
    gd = executor.execute(camp, "graphic_design", tmp_path / "gd")
    assert gd["supported"] is True
    png_path = Path(gd["deliverables"][0]["file_path"])
    assert png_path.exists() and png_path.stat().st_size > 2048

    # Social post, copywriting, research
    for ttype in ("social_media_post", "copywriting", "research"):
        res = executor.execute(camp, ttype, tmp_path / ttype)
        assert res["supported"] is True
        assert res["deliverables"][0]["qc_passed"] is True
        assert Path(res["deliverables"][0]["file_path"]).exists()

    # Honest refusal for unsupported tasks
    unsup = executor.execute(camp, "unsupported", tmp_path / "unsup")
    assert unsup["supported"] is False
    assert unsup["deliverables"] == []
