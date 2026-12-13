# Quality Control Standards Reference

Implemented in `validate_clip_qc()` inside `scripts/video_clipper.py`.

## Automated Video Clip Checks
| Check | Pass Criteria | Defect Action |
| --- | --- | --- |
| Container Integrity | `ffprobe` decodes valid video stream and file >= 1 KB | Reject & regenerate |
| Resolution & Aspect Ratio | Exact `1080x1920` (9:16) or configured target dimensions | Reject & regenerate |
| Frame Rate | `>= 23.9 fps` (default rendered at `30 fps`) | Reject & regenerate |
| Duration Compliance | Within campaign/config `[min_duration_sec, max_duration_sec]` | Reject & regenerate |
| Audio Quality | Audio stream present and `mean_volume_db >= -42.0 dB` (normalized to `-14 LUFS`) | Reject & regenerate |
| Subtitle Synchronization | Non-empty `.ass` dialogue cues, monotonic timestamps, all cues end within clip duration (+1.0s tolerance) | Reject & retry |
| Campaign Compliance | Zero prohibited/banned brief phrases; zero third-party watermarks | Reject & block submission |

## Non-Video Deliverable Checks
- **Graphic Design**: Valid PNG output, exact `1280x720` dimensions, > 2 KB size.
- **Social Media / Copywriting / Research**: Minimum word/character count, brief alignment, zero fabricated citations or specs.

## Rejection Prevention Checklist (Before Publishing)
- [ ] Zero TikTok/Reels/CapCut watermarks or end-cards
- [ ] Subtitles sit inside safe margins (not covered by right-hand engagement icons or bottom captions)
- [ ] First 1–3 seconds open immediately on a strong hook or visual peak
- [ ] Posting account is linked inside Content Rewards
- [ ] Submission URL entered within 30 minutes of posting
