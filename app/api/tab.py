"""Bass and guitar tablature endpoints.

The transcriptions live in app.pipeline.bass_tab and app.pipeline.guitar_tab; this module is the
thin HTTP layer over it, plus the Logic export that reuses the same notes.

The JSON endpoint is deliberately synchronous rather than a job with a progress
stream: the first call on a four-minute stem costs tens of seconds, every call
after it is a cached file read, and the studio can say "transcribing" for one
request far more simply than it can subscribe to another SSE channel.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import tempfile
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from starlette.background import BackgroundTask

from app.core.config import EXTRA_STEM_NAMES, JOB_ID_RE, JOBS_DIR, STEM_NAMES
from app.core.registry import get as registry_get
from app.pipeline.bass_tab import bar_lines, bass_tab, load_beat_grid, tab_text
from app.pipeline.guitar_tab import MAX_CAPO, EngineUnavailable, guitar_tab, tuning_for
from app.pipeline.logic_export import build_logic_zip

logger = logging.getLogger("stemdeck.api")

router = APIRouter(tags=["tab"])


def _job_dir(job_id: str) -> Path:
    """Resolve a job's directory, refusing anything that escapes the library."""
    if not JOB_ID_RE.match(job_id):
        raise HTTPException(status_code=404, detail="job not found")
    jobs_root = JOBS_DIR.resolve()
    job_dir = (JOBS_DIR / job_id).resolve()
    if not job_dir.is_dir() or not job_dir.is_relative_to(jobs_root):
        raise HTTPException(status_code=404, detail="job not found")
    return job_dir


def _slug(title: str | None) -> str:
    safe = re.sub(r"[^a-zA-Z0-9]+", "_", title or "")
    return re.sub(r"_{2,}", "_", safe).strip("_")[:80].strip("_")


async def _tab_for(job_id: str, refresh: bool) -> dict:
    job_dir = _job_dir(job_id)
    try:
        return await asyncio.to_thread(bass_tab, job_dir, job_id, refresh=refresh)
    except FileNotFoundError:
        raise HTTPException(
            status_code=404, detail="this track has no separated bass stem"
        ) from None
    except Exception:
        logger.exception("bass tab failed for job %s", job_id)
        raise HTTPException(status_code=500, detail="could not transcribe the bass stem") from None


@router.get("/{job_id}/bass-tab.json")
async def get_bass_tab_json(
    job_id: str,
    refresh: bool = Query(
        default=False, description="Re-run the transcription, ignoring the cache"
    ),
):
    """Transcribed bass line: notes with times, string/fret, and the bar lines."""
    data = await _tab_for(job_id, refresh)
    # Cached on disk and keyed by job; the browser may hold it for the session.
    return JSONResponse(data, headers={"Cache-Control": "private, max-age=300"})


@router.get("/{job_id}/bass-tab.txt")
async def get_bass_tab_text(job_id: str, refresh: bool = Query(default=False)):
    """The same transcription as plain ASCII tab, barred off the beat grid."""
    return _text_response(job_id, await _tab_for(job_id, refresh), "bass")


def _text_response(job_id: str, data: dict, instrument: str) -> PlainTextResponse:
    job = registry_get(job_id)
    title = (job.title if job else "") or ""
    scale = getattr(job, "scale", None) if job else None
    text = tab_text(
        data,
        title=title,
        sections=list(getattr(job, "sections", None) or []) if job else None,
        bpm=getattr(job, "bpm", None) if job else None,
        # The registry's key already carries its mode ("G maj"), so appending
        # the scale gives "G maj Major". Only a bare note name needs it.
        key=(job.key if " " in job.key else f"{job.key} {scale}".strip())
        if job and getattr(job, "key", None)
        else None,
    )
    # The bass keeps the name it has always had.
    suffix = "tab" if instrument == "bass" else f"{instrument}_tab"
    name = f"{_slug(title) or 'bass'}_{suffix}.txt"
    return PlainTextResponse(
        text,
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


async def _guitar_tab_for(job_id: str, refresh: bool, tuning: str, capo: int, style: str) -> dict:
    job_dir = _job_dir(job_id)
    try:
        tuning_for(tuning)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    try:
        return await asyncio.to_thread(
            guitar_tab, job_dir, refresh=refresh, tuning=tuning, capo=capo, style=style
        )
    except FileNotFoundError:
        raise HTTPException(
            status_code=404, detail="this track has no separated guitar stem"
        ) from None
    except EngineUnavailable:
        logger.exception("guitar tab: no note engine")
        raise HTTPException(
            status_code=503, detail="guitar tab cannot run on this computer"
        ) from None
    except Exception:
        logger.exception("guitar tab failed for job %s", job_id)
        raise HTTPException(
            status_code=500, detail="could not transcribe the guitar stem"
        ) from None


@router.get("/{job_id}/guitar-tab.json")
async def get_guitar_tab_json(
    job_id: str,
    refresh: bool = Query(default=False, description="Re-run the transcription"),
    tuning: str = Query(default="standard", max_length=40),
    capo: int = Query(default=0, ge=0, le=MAX_CAPO),
    style: Literal["picked", "strummed"] = Query(default="picked"),
):
    """The guitar part in the same shape as the bass's, chords and all.

    Not cached by the browser: the bars follow the beat grid, which the user
    can correct, and working the fingering out again is cheap."""
    data = await _guitar_tab_for(job_id, refresh, tuning, capo, style)
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


@router.get("/{job_id}/guitar-tab.txt")
async def get_guitar_tab_text(
    job_id: str,
    tuning: str = Query(default="standard", max_length=40),
    capo: int = Query(default=0, ge=0, le=MAX_CAPO),
    style: Literal["picked", "strummed"] = Query(default="picked"),
):
    """The guitar part as plain ASCII tab."""
    return _text_response(
        job_id, await _guitar_tab_for(job_id, False, tuning, capo, style), "guitar"
    )


@router.get("/{job_id}/logic-export.zip", response_model=None)
async def get_logic_export(
    job_id: str,
    stems: str | None = Query(default=None, description="Comma-separated stems; default all"),
    tab: bool = Query(default=True, description="Include the transcribed bass line as MIDI notes"),
) -> FileResponse:
    """A Logic-ready session: tempo-mapped multi-track MIDI plus the WAV stems.

    The MIDI is what carries the arrangement -- Logic reads its tempo map, bar
    lines, markers and track names -- so the stems land on named tracks at the
    right tempo instead of as six anonymous audio files at 120 BPM.
    """
    job_dir = _job_dir(job_id)
    job = registry_get(job_id)
    if job is None or job.status != "done":
        raise HTTPException(status_code=404, detail="job not ready")

    all_names = (*STEM_NAMES, *EXTRA_STEM_NAMES)
    if stems:
        requested = {s for s in stems.split(",") if s}
        if not requested <= set(all_names):
            raise HTTPException(status_code=422, detail="unknown stem requested")
        wanted = [n for n in all_names if n in requested]
    else:
        wanted = list(all_names)

    jobs_root = JOBS_DIR.resolve()
    stems_dir = (job_dir / "stems").resolve()
    sources: list[tuple[str, Path]] = []
    for name in wanted:
        p = (stems_dir / f"{name}.wav").resolve()
        if p.is_file() and p.is_relative_to(jobs_root):
            sources.append((name, p))
    if not sources:
        raise HTTPException(status_code=404, detail="no stems found")

    tab_data = None
    if tab and any(name == "bass" for name, _ in sources):
        try:
            tab_data = await asyncio.to_thread(bass_tab, job_dir, job_id)
        except Exception:
            # A failed transcription costs the MIDI bass track, not the export.
            logger.exception("logic export: bass transcription failed for %s", job_id)

    beats, bars_raw = await asyncio.to_thread(load_beat_grid, job_dir)
    bars = [{"beat": b["beat"], "beats": b["beats"]} for b in bar_lines(beats, bars_raw)]

    slug = _slug(job.title) or "StemDeck"
    fd, tmp = tempfile.mkstemp(prefix="stemdeck_logic_", suffix=".zip")
    os.close(fd)
    tmp_path = Path(tmp)
    try:
        await asyncio.to_thread(
            build_logic_zip,
            tmp_path,
            slug=slug,
            title=job.title or slug,
            sources=sources,
            tab=tab_data,
            beats=beats,
            bars=bars,
            bpm=float(getattr(job, "bpm", 0) or 120.0),
            sections=list(getattr(job, "sections", None) or []),
        )
    except Exception:
        tmp_path.unlink(missing_ok=True)
        logger.exception("failed to build Logic export for job %s", job_id)
        raise HTTPException(status_code=500, detail="failed to build archive") from None

    return FileResponse(
        tmp_path,
        media_type="application/zip",
        filename=f"{slug}_logic.zip",
        background=BackgroundTask(lambda: tmp_path.unlink(missing_ok=True)),
    )
