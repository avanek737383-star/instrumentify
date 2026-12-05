import os
import mimetypes
from pathlib import Path
from typing import Optional
from fastapi import FastAPI, UploadFile, File, Form, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse, FileResponse, StreamingResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from engine import engine, STORAGE_DIR, SeparationTask, INSTRUMENTS

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="Instrument-ify", version="2.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["*"],
)


class UrlRequest(BaseModel):
    url: str
    mode: str = "cover"  # "cover" (default) or "instrumental"
    instrument: str = "piano"


@app.get("/api/instruments")
async def get_instruments():
    return {"instruments": INSTRUMENTS}


@app.post("/api/url")
async def process_url(req: UrlRequest):
    url = req.url.strip()
    if not url:
        raise HTTPException(status_code=400, detail="URL cannot be empty")
    
    # Create task
    task = engine.create_task(
        title=url,
        source_type="url",
        mode=req.mode,
        instrument=req.instrument
    )
    url_file = task.task_dir / "source_url.txt"
    with open(url_file, "w") as f:
        f.write(url)
    
    return {"status": "ok", "task_id": task.id}


@app.post("/api/upload")
async def process_upload(
    file: UploadFile = File(...),
    mode: str = Form("cover"),
    instrument: str = Form("piano")
):
    filename = file.filename or "uploaded_song"
    clean_title = Path(filename).stem.replace("_", " ")
    
    task = engine.create_task(
        title=clean_title,
        source_type="upload",
        mode=mode,
        instrument=instrument
    )
    input_file = task.task_dir / "input_raw"
    
    # Stream content to disk
    with open(input_file, "wb") as buffer:
        while chunk := await file.read(1024 * 1024):  # 1MB chunks
            buffer.write(chunk)
            
    return {"status": "ok", "task_id": task.id}


@app.get("/api/tasks/{task_id}")
async def get_task_status(task_id: str):
    task = engine.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    return task.to_dict()


@app.delete("/api/tasks/{task_id}")
async def delete_task(task_id: str):
    success = engine.delete_task(task_id)
    if not success:
        raise HTTPException(status_code=404, detail="Task not found")
    return {"status": "ok"}


@app.post("/api/tasks/{task_id}/trash")
async def trash_task_endpoint(task_id: str):
    return engine.trash_task(task_id)


@app.get("/api/recent")
async def get_recent():
    return {"recent": engine.get_recent_tasks()}


def range_streamer(file_path: Path, start: int, end: int, chunk_size: int = 128 * 1024):
    with open(file_path, "rb") as f:
        f.seek(start)
        remaining = end - start + 1
        while remaining > 0:
            read_size = min(chunk_size, remaining)
            data = f.read(read_size)
            if not data:
                break
            remaining -= len(data)
            yield data


@app.get("/api/audio/{task_id}/{stem_name}")
async def stream_audio(task_id: str, stem_name: str, request: Request):
    task = engine.get_task(task_id)
    if not task or task.status != "completed":
        raise HTTPException(status_code=404, detail="Audio track not ready or not found")

    filename = task.stems.get(stem_name)
    if not filename:
        raise HTTPException(status_code=404, detail=f"Track '{stem_name}' not found")

    file_path = task.task_dir / filename
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="Audio file missing on disk")

    file_size = file_path.stat().st_size
    content_type, _ = mimetypes.guess_type(str(file_path))
    content_type = content_type or "audio/mpeg"

    range_header = request.headers.get("range")
    if range_header:
        try:
            byte_range = range_header.replace("bytes=", "").strip()
            parts = byte_range.split("-")
            start = int(parts[0]) if parts[0] else 0
            end = int(parts[1]) if parts[1] else file_size - 1
            if end >= file_size:
                end = file_size - 1
            content_length = end - start + 1
            
            headers = {
                "Content-Range": f"bytes {start}-{end}/{file_size}",
                "Accept-Ranges": "bytes",
                "Content-Length": str(content_length),
                "Content-Type": content_type,
            }
            return StreamingResponse(
                range_streamer(file_path, start, end),
                status_code=status.HTTP_206_PARTIAL_CONTENT,
                headers=headers,
            )
        except Exception:
            pass

    headers = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(file_size),
        "Content-Type": content_type,
    }
    return StreamingResponse(range_streamer(file_path, 0, file_size - 1), headers=headers)


@app.get("/api/download/{task_id}/{stem_name}")
async def download_stem(task_id: str, stem_name: str):
    task = engine.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    filename = task.stems.get(stem_name)
    if not filename:
        raise HTTPException(status_code=404, detail="Stem not found")

    file_path = task.task_dir / filename
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="File missing")

    safe_title = "".join(c for c in task.title if c.isalnum() or c in (" ", "-", "_")).strip()
    ext = file_path.suffix.lower()
    
    stem_display = stem_name.replace("_", " ").title()
    download_filename = f"{safe_title} - {stem_display}{ext}"

    media_type = "audio/midi" if ext == ".mid" else "audio/mpeg"

    return FileResponse(
        path=file_path,
        media_type=media_type,
        filename=download_filename,
    )


# Serve static web frontend
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

@app.get("/")
async def root():
    index_file = STATIC_DIR / "index.html"
    if index_file.exists():
        return FileResponse(index_file)
    return {"message": "Instrument-ify API is active. Static frontend missing."}
