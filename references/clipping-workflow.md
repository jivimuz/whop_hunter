# Video Clipping Workflow Reference

Implemented in `scripts/video_clipper.py` (`VideoClippingEngine`).

## Stage 1 — Source Analysis
1. Inspect local or explicitly campaign-authorized video with `ffprobe` (width, height, FPS, duration, audio/video codecs).
2. Detect silence spans via FFmpeg `silencedetect` and scene transitions via FFmpeg `select='gt(scene,0.35)',showinfo`.
3. Transcribe speech via pluggable backend (`faster-whisper`, `openai-whisper`, or supplied `.srt`/`.vtt`/`.json` transcript). **Never invent dialogue or timestamps** — when no STT backend or transcript is available, clip boundaries rely solely on real non-silent audio/scene intervals.

## Stage 2 — Clip Selection
- Ranks non-overlapping candidate windows (default `15–58s`, honoring campaign min/max duration).
- Combines power-word hooks, curiosity questions, numeric specificity, post-pause openings, and optional LLM reasoning (`tier="reasoning"`).
- Every `ClipCandidate` records exact `start_sec`, `end_sec`, `duration_sec`, `topic`, `hook`, `viral_potential`, `reason`, and `transcript_excerpt`.

## Stage 3 — Professional 9:16 Short-Form Editing
- Target format: `1080x1920` (9:16), `30 fps`, H.264 (`libx264`, CRF 20, `yuv420p`, `+faststart`), AAC `192k` @ `48kHz`.
- **Smart Vertical Reframing**: Face-centered horizontal tracking via OpenCV Haar cascade when `cv2` is installed, falling back to safe center crop preserving vertical resolution.
- **Dynamic Synchronized Subtitles**: Generates SubStation Alpha (`.ass`) subtitles in 3–4 word punchy chunks placed inside the 9:16 social safe zone (`MarginV=340`, `MarginR=140`) with gold keyword highlighting and bold black outline.
- **Audio & Color**: Broadcast-standard `loudnorm=I=-14:TP=-1.5:LRA=11` normalization and subtle natural `eq=contrast=1.04:saturation=1.06:brightness=0.01`.
- **Thumbnail**: Automatically extracts a crisp frame (`clip_XX_thumb.jpg`).

## Stage 4 — Automated Quality Control
Every rendered clip passes through `validate_clip_qc()` before being marked eligible for submission. Defective clips are automatically retried up to `clipping.qc.max_retry_attempts`.
