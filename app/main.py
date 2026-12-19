"""Web-App zum Verwalten von 3D-Druckvorlagen."""

from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from pydantic import BaseModel
from sqlalchemy.orm import Session, selectinload

from .db import get_session
from .importer import parse_renames, plan_import
from .models import STATUSES, File, Model, Tag
from .storage import absolute_path, file_kind, get_or_create_tags, parse_tags, store_file
from .thumbnails import (
    MAX_THUMBNAIL_BYTES,
    extract_3mf_thumbnail,
    has_thumbnail,
    save_thumbnail,
    thumbnail_ids,
    thumbnail_path,
)

BASE_DIR = Path(__file__).parent

app = FastAPI(title="3D-Druckvorlagen")
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=BASE_DIR / "templates")


def _filesize(num: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if num < 1024 or unit == "GB":
            return f"{num:.0f} {unit}" if unit == "B" else f"{num:.1f} {unit}".replace(".", ",")
        num /= 1024
    return str(num)


templates.env.filters["filesize"] = _filesize

DbSession = Annotated[Session, Depends(get_session)]


@app.get("/", response_class=HTMLResponse)
def index(request: Request, session: DbSession):
    models = session.scalars(
        select(Model)
        .options(selectinload(Model.tags), selectinload(Model.files))
        .order_by(Model.created_at.desc(), Model.id.desc())
    ).all()
    thumbs = thumbnail_ids()
    previews = {m.id for m in models if m.id in thumbs or _first_image(m)}
    return templates.TemplateResponse(
        request, "index.html", {"models": models, "previews": previews}
    )


VIEWABLE = {".stl", ".3mf", ".obj"}


def _first_image(model: Model) -> File | None:
    images = [f for f in model.files if f.kind == "image" and not f.filename.lower().endswith(".svg")]
    return images[0] if images else None


def _try_3mf_thumbnail(model: Model) -> bool:
    for f in model.files:
        if f.filename.lower().endswith(".3mf"):
            data = extract_3mf_thumbnail(absolute_path(f.stored_path))
            if data:
                save_thumbnail(model.id, data)
                return True
    return False


@app.get("/models/new", response_class=HTMLResponse)
def new_model(request: Request, session: DbSession):
    all_tags = session.scalars(select(Tag.name).order_by(func.lower(Tag.name))).all()
    return templates.TemplateResponse(
        request,
        "new.html",
        {"statuses": STATUSES, "all_tags": all_tags, "error": None, "form": {}},
    )


@app.post("/models", response_class=HTMLResponse)
def create_model(
    request: Request,
    session: DbSession,
    title: Annotated[str, Form()] = "",
    description: Annotated[str, Form()] = "",
    tags: Annotated[str, Form()] = "",
    status: Annotated[str, Form()] = "",
    files: list[UploadFile] | None = None,
):
    uploads = [f for f in (files or []) if f.filename]
    title = title.strip()
    if not title and uploads:
        title = Path(uploads[0].filename).stem
    error = None
    if not uploads:
        error = "Bitte mindestens eine Datei auswählen."
    elif status not in STATUSES:
        error = "Unbekannter Status."
    if error:
        all_tags = session.scalars(select(Tag.name).order_by(func.lower(Tag.name))).all()
        form = {"title": title, "description": description, "tags": tags, "status": status}
        return templates.TemplateResponse(
            request,
            "new.html",
            {"statuses": STATUSES, "all_tags": all_tags, "error": error, "form": form},
            status_code=400,
        )

    model = _save_model(session, title, description, tags, status, uploads)
    return RedirectResponse(f"/models/{model.id}", status_code=303)


def _save_model(
    session: Session,
    title: str,
    description: str,
    tags: str,
    status: str,
    uploads: list[UploadFile],
    source_path: str | None = None,
) -> Model:
    model = Model(
        title=title[:300], description=description.strip(), status=status, source_path=source_path
    )
    model.tags = get_or_create_tags(session, parse_tags(tags))
    session.add(model)
    session.flush()  # ID für den Ablageordner
    for upload in uploads:
        stored_path, size = store_file(model.id, upload.filename, upload.file)
        model.files.append(
            File(
                filename=Path(stored_path).name,
                stored_path=stored_path,
                size=size,
                kind=file_kind(upload.filename),
            )
        )
    session.commit()
    if not _first_image(model):
        _try_3mf_thumbnail(model)
    return model


# --- Ordner-Import -----------------------------------------------------------


@app.get("/import", response_class=HTMLResponse)
def import_page(request: Request):
    return templates.TemplateResponse(request, "import.html", {})


class PlanRequest(BaseModel):
    paths: list[str]
    bundles: list[str] | None = None
    renames: str = ""


@app.post("/api/import/plan")
def import_plan(body: PlanRequest, session: DbSession):
    plan = plan_import(body.paths, bundles=body.bundles, renames=parse_renames(body.renames))
    existing = set(
        session.scalars(select(Model.source_path).where(Model.source_path.is_not(None))).all()
    )
    data = plan.as_dict()
    for m in data["models"]:
        m["exists"] = m["source_path"] in existing
    return data


@app.post("/api/import/model")
def import_model(
    session: DbSession,
    source_path: Annotated[str, Form()],
    title: Annotated[str, Form()],
    tags: Annotated[str, Form()] = "",
    status: Annotated[str, Form()] = "",
    files: list[UploadFile] | None = None,
):
    uploads = [f for f in (files or []) if f.filename]
    if not uploads:
        return JSONResponse({"error": "Keine Dateien"}, status_code=400)
    if status not in STATUSES:
        return JSONResponse({"error": "Unbekannter Status"}, status_code=400)
    existing = session.scalar(select(Model).where(Model.source_path == source_path))
    if existing is not None:
        return {"id": existing.id, "skipped": True}
    model = _save_model(session, title.strip() or "Ohne Titel", "", tags, status, uploads, source_path)
    return {"id": model.id, "skipped": False}


@app.get("/models/{model_id}", response_class=HTMLResponse)
def model_detail(model_id: int, request: Request, session: DbSession):
    model = session.get(Model, model_id)
    if model is None:
        raise HTTPException(404, "Modell nicht gefunden")
    viewable = [f for f in model.files if Path(f.filename).suffix.lower() in VIEWABLE]
    images = [f for f in model.files if f.kind == "image"]
    return templates.TemplateResponse(
        request,
        "detail.html",
        {
            "model": model,
            "viewable": viewable,
            "images": images,
            "needs_thumbnail": not (has_thumbnail(model.id) or _first_image(model)),
        },
    )


@app.get("/models/{model_id}/preview")
def model_preview(model_id: int, session: DbSession):
    """Vorschaubild: Foto aus den Dateien, sonst gespeichertes Vorschaubild."""
    model = session.get(Model, model_id)
    if model is None:
        raise HTTPException(404, "Modell nicht gefunden")
    image = _first_image(model)
    if image:
        return FileResponse(absolute_path(image.stored_path), content_disposition_type="inline")
    if has_thumbnail(model_id):
        return FileResponse(thumbnail_path(model_id), media_type="image/png")
    raise HTTPException(404, "Kein Vorschaubild")


@app.post("/api/models/{model_id}/thumbnail")
async def upload_thumbnail(model_id: int, request: Request, session: DbSession):
    if session.get(Model, model_id) is None:
        raise HTTPException(404, "Modell nicht gefunden")
    data = await request.body()
    if len(data) > MAX_THUMBNAIL_BYTES:
        raise HTTPException(413, "Bild zu groß")
    try:
        save_thumbnail(model_id, data)
    except ValueError:
        raise HTTPException(400, "Kein gültiges PNG") from None
    return Response(status_code=204)


@app.get("/api/thumbnails/missing")
def missing_thumbnails(session: DbSession):
    """Modelle ohne Vorschaubild. 3MF-Vorschaubilder werden dabei direkt ausgelesen."""
    thumbs = thumbnail_ids()
    result = []
    models = session.scalars(select(Model).options(selectinload(Model.files))).all()
    for model in models:
        if model.id in thumbs or _first_image(model):
            continue
        if _try_3mf_thumbnail(model):
            continue
        viewable = [
            {"id": f.id, "filename": f.filename, "size": f.size}
            for f in model.files
            if Path(f.filename).suffix.lower() in VIEWABLE
        ]
        if viewable:
            result.append({"id": model.id, "title": model.title, "files": viewable})
    return {"models": result}


@app.get("/thumbnails", response_class=HTMLResponse)
def thumbnails_page(request: Request):
    return templates.TemplateResponse(request, "thumbnails.html", {})


@app.get("/files/{file_id}/view")
def view_file(file_id: int, session: DbSession):
    file = session.get(File, file_id)
    if file is None:
        raise HTTPException(404, "Datei nicht gefunden")
    path = absolute_path(file.stored_path)
    if not path.is_file():
        raise HTTPException(404, "Datei fehlt im Speicher")
    return FileResponse(path, content_disposition_type="inline")


@app.get("/files/{file_id}/download")
def download_file(file_id: int, session: DbSession):
    file = session.get(File, file_id)
    if file is None:
        raise HTTPException(404, "Datei nicht gefunden")
    path = absolute_path(file.stored_path)
    if not path.is_file():
        raise HTTPException(404, "Datei fehlt im Speicher")
    return FileResponse(path, filename=file.filename)
