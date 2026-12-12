"""Standalone "add captions to a finished clip" job.

Takes a COMPLETED render job and burns captions onto a NEW copy of its
finished MP4 — never the original, never a re-render of footage, voiceover
or script. Reuses the render pipeline's own pieces instead of duplicating
them:

* ``transcribe.transcribe_words`` — faster-whisper, local, word timestamps
* ``subtitles.write_srt_from_words`` / ``write_ass_karaoke`` — SRT + ASS
* ``render`` burn step — FFmpeg ``ass``/``subtitles`` filter, source FPS
  exactly, burn as the last video filter (render.py ~3385-3500)

Two paths, in order:
(a) FAST — a captions.srt/.ass already on disk for the source job (its
    render work dir, if it survived) is reused as-is.
(b) SLOW — otherwise the finished MP4's audio is extracted and transcribed
    with faster-whisper, then SRT/ASS are built from the word timestamps.

The finished MP4 is fetched from the storage backend by key
(``storage.download_object``); the captioned copy is uploaded back with
``storage.save_file`` under a new key, so the existing download endpoint
and job payload keep working. The original file is never overwritten.

Fails cleanly: no word timestamps, a failed FFmpeg burn, or a failed
download/upload marks the job ``failed`` with an error message and leaves
no partial MP4 presented as done.
"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
from datetime import datetime, timezone
from pathlib import Path

from .db import get_db
from .storage import get_storage
from . import render as render_service
from .subtitles import write_ass_karaoke, write_srt_from_words
from .transcribe import transcribe_words

logger = logging.getLogger("facelessforge.add_captions")

MAX_SOURCE_BYTES = 1024 * 1024 * 1024  # 1 GiB — finished renders are ~10-60 MB


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _update_job(job_id: str, **patch) -> None:
    db = get_db()
    patch.setdefault("updated_at", _now())
    await db.render_jobs.update_one({"id": job_id}, {"$set": patch})


async def _probe(path: Path) -> dict:
    """ffprobe a finished MP4. Falls back to the project's aspect dims."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffprobe", "-v", "quiet", "-print_format", "json",
            "-show_streams", "-show_format", str(path),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=60)
        info = json.loads(out.decode("utf-8") or "{}")
        stream = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), {})
        fps_raw = str(stream.get("avg_frame_rate") or "30/1")
        num, _, den = fps_raw.partition("/")
        fps = float(num) / float(den or 1) if num else 30.0
        return {
            "width": int(stream.get("width") or 1080),
            "height": int(stream.get("height") or 1920),
            "fps": fps if fps > 0 else 30.0,
            "duration": float(info.get("format", {}).get("duration") or 0),
        }
    except Exception as exc:  # noqa: BLE001
        logger.warning("add-captions probe failed for %s: %s — using 1080x1920@30", path, exc)
        return {"width": 1080, "height": 1920, "fps": 30.0, "duration": 0.0}


def _find_caption_files(project_id: str, source_job_id: str) -> tuple[Path | None, Path | None]:
    """Look for a captions.ass/.srt left over from the source render.

    Completed renders delete their work dir, so this usually finds nothing —
    that is expected, and the Whisper path below is the normal one. Failed
    or interrupted renders sometimes leave _work_* dirs behind.
    """
    base = render_service.STATIC_RENDERS / project_id
    candidates: list[Path] = []
    if base.exists():
        # The source job's own work dir first, then any other work dir, then
        # any captions file sitting directly under the project dir.
        candidates.extend(sorted((base / f"_work_{source_job_id}").glob("captions.*")))
        candidates.extend(sorted(base.glob("_work_*/captions.*")))
        candidates.extend(sorted(base.glob("captions.*")))
    ass = next((p for p in candidates if p.suffix == ".ass" and p.stat().st_size > 0), None)
    srt = next((p for p in candidates if p.suffix == ".srt" and p.stat().st_size > 0), None)
    return ass, srt


async def run_add_captions(project_id: str, source_job_id: str, job_id: str, requested_by: str) -> None:
    """Background worker for one add-captions job. Never raises out."""
    db = get_db()
    work_dir = render_service.STATIC_RENDERS / project_id / f"_captions_{job_id}"
    try:
        source = await db.render_jobs.find_one({"id": source_job_id, "project_id": project_id}, {"_id": 0})
        if not source:
            raise RuntimeError("Source render not found")
        if str(source.get("status", "")).lower() not in render_service.COMPLETED_RENDER_STATUS_VALUES:
            raise RuntimeError("Only a completed render can have captions added")
        await _update_job(job_id, status="rendering", current_step="downloading_video",
                          progress=10, started_at=_now())
        work_dir.mkdir(parents=True, exist_ok=True)
        src = work_dir / "source.mp4"

        # ---- 1. Fetch the finished MP4 (never the original's storage key) ----
        downloaded = False
        key = source.get("output_storage_key")
        if key:
            downloaded = await asyncio.to_thread(
                get_storage().download_object, key, src, max_bytes=MAX_SOURCE_BYTES)
        if not downloaded:
            for fallback in (render_service.STATIC_RENDERS / project_id / f"{source_job_id}_verify.mp4",
                             render_service.STATIC_RENDERS / project_id / f"{source_job_id}.mp4"):
                if fallback.exists() and fallback.stat().st_size > 0:
                    shutil.copy2(fallback, src)
                    downloaded = True
                    break
        if not downloaded or not src.exists() or src.stat().st_size == 0:
            raise RuntimeError("Finished video could not be downloaded from storage")
        probe = await _probe(src)
        width, height, fps = probe["width"], probe["height"], probe["fps"]
        duration = float(source.get("duration") or probe["duration"] or 0)

        # ---- 2. Captions file: reuse an existing one, else Whisper it ----
        captions_source: str | None = None
        ass_path = work_dir / "captions.ass"
        srt_path = work_dir / "captions.srt"
        found_ass, found_srt = _find_caption_files(project_id, source_job_id)
        if found_ass is not None:
            shutil.copy2(found_ass, ass_path)
            captions_source = "existing_ass"
        elif found_srt is not None:
            shutil.copy2(found_srt, srt_path)
            captions_source = "existing_srt"
        else:
            await _update_job(job_id, current_step="transcribing_audio", progress=35)
            audio_path = work_dir / "audio.wav"
            ok, err = await render_service._run_ffmpeg([
                render_service.FFMPEG_BIN, "-y", "-i", str(src),
                "-vn", "-ac", "1", "-ar", "16000", str(audio_path),
            ])
            if not ok or not audio_path.exists() or audio_path.stat().st_size == 0:
                raise RuntimeError(f"Audio extraction failed: {err[-300:]}")
            words = await transcribe_words(audio_path)
            if not words:
                raise RuntimeError(
                    "Caption alignment failed: transcription produced no word "
                    "timestamps. The finished video has no usable narration to caption.")
            write_srt_from_words(words, srt_path, words_per_cue=7, fit_scale=1.0,
                                 video_end=duration or None)
            write_ass_karaoke(words, ass_path, words_per_cue=7,
                              play_res_x=width, play_res_y=height,
                              fit_scale=1.0, video_end=duration or None)
            captions_source = "whisper"
        burn_src: Path | None = None
        burn_is_ass = False
        if ass_path.exists() and ass_path.stat().st_size > 0:
            burn_src, burn_is_ass = ass_path, True
        elif srt_path.exists() and srt_path.stat().st_size > 0:
            burn_src, burn_is_ass = srt_path, False
        if burn_src is None:
            raise RuntimeError("No captions file could be produced for this video")

        # ---- 3. Burn — same filter the render pipeline uses, audio copied ----
        await _update_job(job_id, current_step="burning_subtitles", progress=70)
        burned = work_dir / "captioned.mp4"
        escaped = burn_src.as_posix().replace(":", r"\:").replace("'", r"\'")
        if burn_is_ass:
            vf = f"ass='{escaped}'"
        else:
            vf = f"subtitles='{escaped}':force_style='{render_service.subtitle_style_for(width, height)}'"
        ok, err = await render_service._run_ffmpeg([
            render_service.FFMPEG_BIN, "-y",
            "-r", str(fps), "-i", str(src),
            "-vf", vf,
            "-r", str(fps),
            "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
            "-c:a", "copy", "-movflags", "+faststart",
            str(burned),
        ])
        if not ok or not burned.exists() or burned.stat().st_size == 0:
            raise RuntimeError(f"Subtitle burn-in failed: {err[-300:]}")

        # ---- 4. Upload the captioned copy under a NEW key; original untouched ----
        await _update_job(job_id, current_step="uploading_video", progress=90)
        verify_local = work_dir / "captioned_verify.mp4"
        shutil.copy2(burned, verify_local)
        store = get_storage()
        new_key = f"renders/{project_id}/{job_id}_captions.mp4"
        saved = await asyncio.to_thread(store.save_file, burned, new_key, content_type="video/mp4")
        out_probe = await _probe(verify_local) if verify_local.exists() else probe
        await _update_job(
            job_id, status="completed", current_step="completed", progress=100,
            output_path=str(saved.file_path) if saved.file_path else None,
            output_url=saved.url, output_relative_url=saved.preview_path,
            output_storage_mode=store.mode, output_storage_key=saved.key,
            file_size=(saved.file_path.stat().st_size if saved.file_path and saved.file_path.exists()
                       else verify_local.stat().st_size if verify_local.exists() else None),
            duration=duration or out_probe["duration"],
            completed_at=_now(), error_message=None,
            captions_burned=True, captions_source=captions_source,
            source_job_id=source_job_id,
        )
        logger.info("add-captions done project=%s source=%s job=%s via=%s",
                    project_id, source_job_id, job_id, captions_source)
    except Exception as exc:  # noqa: BLE001 — fail cleanly, never present a partial file
        logger.exception("add-captions failed project=%s source=%s job=%s: %s",
                         project_id, source_job_id, job_id, exc)
        await _update_job(job_id, status="failed", current_step="failed",
                          error_message=str(exc)[:500], completed_at=_now())
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
