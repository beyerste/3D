"""Web-App zum Verwalten von 3D-Druckvorlagen."""

import hashlib
import math
from collections import Counter
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated

import re
import shutil
import time
import unicodedata
from urllib.parse import quote, urlsplit

from fastapi import Depends, FastAPI, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload
from sqlalchemy.orm.exc import StaleDataError

from .auth import (
    COOKIE_NAME,
    SESSION_SECONDS,
    admin_count,
    check_file_link_token,
    create_user,
    distinct_labels,
    ensure_initial_admin,
    find_user,
    hash_password,
    make_file_link_token,
    make_session_cookie,
    producer_name_hint,
    set_names,
    set_role,
    user_count,
    user_from_cookie,
    user_key,
    users_by_name,
    validate_names,
    validate_new_user,
    validate_password,
    verify_password,
)
from . import __version__, estimates, slicing, updates
from .db import get_engine, get_session, open_session
from .importer import clean_title, parse_renames, plan_import, thingiverse_url
from .meta3mf import list_3mf_images, read_3mf_image, read_3mf_meta, read_3mf_slices
from .models import (
    PRINT_RESULTS,
    ROLES,
    STATUSES,
    TRASH_DAYS,
    Favorite,
    File,
    Model,
    Print,
    Printer,
    PrintJob,
    Spool,
    SpoolUsage,
    Tag,
    User,
    join_filaments,
    model_tags,
)
from .avatars import MAX_AVATAR_BYTES, avatar_path, delete_avatar, save_avatar
from .colors import COLOR_GROUPS
from .config import files_dir
from .spool_match import (
    Change,
    Need,
    assign_spools,
    dump_changes,
    job_changes,
    job_needs,
    missing_in_changer,
    model_needs,
    pair_changes,
)
from .storage import (
    absolute_path,
    file_kind,
    get_or_create_tags,
    parse_tags,
    move_stored_file,
    safe_filename,
    sha256_of,
    store_file,
    tag_key,
)
from .thumbnails import (
    MAX_THUMBNAIL_BYTES,
    extract_3mf_thumbnail,
    delete_snapshot,
    delete_thumbnail,
    has_thumbnail,
    save_snapshot,
    save_thumbnail,
    snapshot_path,
    thumbnail_ids,
    thumbnail_path,
)
from .zipstream import stream_zip

BASE_DIR = Path(__file__).parent


@asynccontextmanager
async def lifespan(_: FastAPI):
    get_engine()  # Datenbank anlegen/ergänzen, bevor Hintergrundarbeit und Anfragen gleichzeitig zugreifen
    estimates.start()
    updates.start()
    yield
    updates.stop()
    estimates.stop()


app = FastAPI(title="3D-Druckvorlagen", version=__version__, lifespan=lifespan)


PUBLIC_PATHS = {"/login"}
# Signierte, kurzlebige Download-Links (für Bambu Studio, das sich nicht anmelden kann).
PUBLIC_PREFIXES = ("/link/",)


@app.middleware("http")
async def login_required(request: Request, call_next):
    """Anmeldung verlangen, sobald es Benutzer gibt (der erste Admin entsteht aus APP_PASSWORD)."""
    request.state.user = None
    request.state.auth_active = False
    if request.url.path.startswith("/static/"):
        response = await call_next(request)
        # Browser (v. a. Safari) sollen nach einem Update nicht mit alten Skripten weiterlaufen:
        # immer kurz nachfragen, unverändert kommt dann nur ein 304 zurück.
        response.headers.setdefault("Cache-Control", "no-cache")
        return response
    with open_session() as session:
        ensure_initial_admin(session)
        if user_count(session):
            request.state.auth_active = True
            request.state.user = user_from_cookie(session, request.cookies.get(COOKIE_NAME))
    if (
        request.state.auth_active
        and request.state.user is None
        and request.url.path not in PUBLIC_PATHS
        and not request.url.path.startswith(PUBLIC_PREFIXES)
    ):
        if request.method != "GET" or request.url.path.startswith("/api/"):
            return JSONResponse({"detail": "Anmeldung erforderlich"}, status_code=401)
        target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        next_param = "" if target == "/" else f"?next={quote(target, safe='')}"
        return RedirectResponse(f"/login{next_param}", status_code=303)
    return await call_next(request)

app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=BASE_DIR / "templates")


def _asset_version() -> str:
    """Kurzer Hash über die eigenen Skripte/Styles, als ?v=… an deren URLs (Cache-Busting nach Updates)."""
    digest = hashlib.sha256()
    for path in sorted((BASE_DIR / "static").glob("*.*")):
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()[:10]


templates.env.globals["asset_version"] = _asset_version()
templates.env.globals["app_version"] = __version__


def _filesize(num: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if num < 1024 or unit == "GB":
            return f"{num:.0f} {unit}" if unit == "B" else f"{num:.1f} {unit}".replace(".", ",")
        num /= 1024
    return str(num)


templates.env.filters["filesize"] = _filesize


def _duration(seconds: int) -> str:
    """9300 -> '2 Std. 35 Min.'"""
    hours, minutes = divmod(max(1, round(seconds / 60)), 60)
    return " ".join([f"{hours} Std."] * bool(hours) + [f"{minutes} Min."] * bool(minutes))


def _grams(value: float) -> str:
    """12.34 -> '12,3 g', ab 100 g ohne Nachkommastelle."""
    text = f"{value:.0f}" if value >= 100 else f"{value:.1f}".removesuffix(".0")
    return text.replace(".", ",") + " g"


def _euro(value: float) -> str:
    return f"{value:.2f}".replace(".", ",") + " €"


def _meters(value: float) -> str:
    return f"{value:.1f}".replace(".", ",") + " m"


templates.env.filters["euro"] = _euro
templates.env.filters["meters"] = _meters
templates.env.filters["duration"] = _duration
templates.env.filters["grams"] = _grams

DbSession = Annotated[Session, Depends(get_session)]


# --- Private Modelle -------------------------------------------------------------


def _viewer_id(request: Request) -> int | None:
    user = request.state.user
    return user.id if user is not None else None


def _allowed(request: Request):
    """Bedingung für Modelle, die der angemeldete Benutzer sehen darf: öffentliche und eigene private."""
    viewer = _viewer_id(request)
    public = Model.private_owner_id.is_(None)
    return public if viewer is None else or_(public, Model.private_owner_id == viewer)


def _visible(request: Request):
    """Wie _allowed, aber ohne Modelle im Papierkorb."""
    return and_(_allowed(request), Model.deleted_at.is_(None))


def _can_see(request: Request, model: Model, *, trashed: bool = False) -> bool:
    """Darf der Benutzer das Modell sehen? Modelle im Papierkorb nur mit trashed=True."""
    if model.deleted_at is not None and not trashed:
        return False
    return model.private_owner_id is None or model.private_owner_id == _viewer_id(request)


def _can_edit(request: Request, model: Model) -> bool:
    """Bearbeiten und Löschen darf nur, wer das Modell hinzugefügt hat, und Admins (ohne Benutzer: jeder)."""
    if not request.state.auth_active:
        return True
    user = request.state.user
    if user is None:
        return False
    return user.is_admin or model.created_by_id == user.id


templates.env.globals["can_edit"] = _can_edit


def _can_edit_print(request: Request, entry: Print) -> bool:
    """Einträge im Druckprotokoll ändert, wer sie angelegt hat, und Admins (ohne Benutzer: jeder)."""
    if not request.state.auth_active:
        return True
    user = request.state.user
    return user is not None and (user.is_admin or entry.user_id == user.id)


def _can_produce(request: Request) -> bool:
    """Drucker, Filamentlager und Druckaufträge verwalten Producer und Admins (ohne Benutzer: jeder)."""
    if not request.state.auth_active:
        return True
    user = request.state.user
    return user is not None and (user.is_admin or user.is_producer)


def _require_producer(request: Request) -> None:
    if not _can_produce(request):
        raise HTTPException(403, "Nur für Producer und Admins")


def _owns(request: Request, user_id: int | None) -> bool:
    """Gehört ein Drucker oder Auftrag dem angemeldeten Producer? Ohne Besitzer sind die Admins zuständig."""
    if not request.state.auth_active:
        return True
    user = request.state.user
    if user is None or not _can_produce(request):
        return False
    return user_id == user.id or (user_id is None and user.is_admin)


def _can_edit_printer(request: Request, printer: Printer) -> bool:
    """Drucker verwaltet der Producer, dem sie gehören; Admins verwalten alle."""
    return _owns(request, printer.created_by_id) or (request.state.user is not None and request.state.user.is_admin)


def _can_edit_spool(request: Request, spool: Spool) -> bool:
    """Spulen verwaltet der Producer, dem sie gehören; Admins verwalten alle."""
    return _owns(request, spool.created_by_id) or (request.state.user is not None and request.state.user.is_admin)


def _belongs_to(spool: Spool, producer: User | None) -> bool:
    """Darf dieser Producer die Spule verwenden? Spulen ohne Besitzer gehören den Admins (producer None)."""
    if spool.created_by is None:
        return producer is None or producer.is_admin
    return spool.created_by.is_admin if producer is None else spool.created_by_id == producer.id


def _can_manage_job(request: Request, job: PrintJob) -> bool:
    """Einplanen und erledigen darf einen Auftrag nur der Producer, dem er zugewiesen ist."""
    return _owns(request, job.producer_id)


def _is_own_order(request: Request, job: PrintJob) -> bool:
    return job.user_id is not None and job.user_id == _viewer_id(request)


def _can_see_job(request: Request, job: PrintJob) -> bool:
    """Einen Auftrag sehen nur sein Producer und wer ihn erteilt hat, auch Admins sonst nicht."""
    return _can_see(request, job.model) and (_can_manage_job(request, job) or _is_own_order(request, job))


def _can_edit_job(request: Request, job: PrintJob) -> bool:
    """Ändern darf der Producer, und bis zum Einplanen auch, wer den Auftrag erteilt hat."""
    return _can_manage_job(request, job) or (_is_own_order(request, job) and job.printer_id is None)


def _open_job_count(request: Request) -> tuple[int, int]:
    """Offene Druckaufträge, die der Benutzer sehen darf, und wie viele davon noch nicht eingeplant sind (Menü)."""
    with open_session() as session:
        jobs = session.scalars(select(PrintJob).join(PrintJob.model).where(_visible(request))).all()
        planned = [j.printer_id is not None for j in jobs if _can_see_job(request, j)]
        return len(planned), planned.count(False)


templates.env.globals["open_job_count"] = _open_job_count
templates.env.globals["can_produce"] = _can_produce
templates.env.globals["distinct_labels"] = distinct_labels
templates.env.globals["can_edit_printer"] = _can_edit_printer
templates.env.globals["can_edit_spool"] = _can_edit_spool
templates.env.globals["belongs_to"] = _belongs_to
templates.env.globals["can_manage_job"] = _can_manage_job
templates.env.globals["owns"] = _owns
templates.env.globals["can_edit_job"] = _can_edit_job
templates.env.globals["can_edit_print"] = _can_edit_print
templates.env.globals["print_results"] = PRINT_RESULTS
templates.env.globals["color_groups"] = list(COLOR_GROUPS)


def _private_owner(request: Request, private: str | bool) -> int | None:
    """Besitzer für ein als privat markiertes Modell (nur mit Anmeldung möglich)."""
    return _viewer_id(request) if private else None


def _norm(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def _matches(model: Model, words: list[str]) -> bool:
    haystack = _norm(
        " ".join([model.title, model.description, model.filaments, *(t.name for t in model.tags), *(f.filename for f in model.files)])
    ).replace("+", " ").replace("_", " ")
    return all(w in haystack for w in words)


def _title_sort_key(model: Model) -> list:
    """Alphabetisch, ohne Groß/klein, Zahlen natürlich sortiert ("Teil 2" vor "Teil 10")."""
    title = _norm(model.title).replace("+", " ").replace("_", " ").strip()
    # Umlaute wie im Telefonbuch einsortieren: "Ärmel" bei A, nicht hinter Z
    title = "".join(c for c in unicodedata.normalize("NFD", title) if not unicodedata.combining(c))
    return [(0, int(part), "") if part.isdigit() else (1, 0, part) for part in re.split(r"(\d+)", title) if part]


SORTS = {
    "az": "A–Z",
    "neu": "Neueste zuerst",
    "favoriten": "Favoriten zuerst",
    "gedruckt": "Zuletzt gedruckt",
    "oft": "Am häufigsten gedruckt",
}


def _sorted_models(session: Session, models: list[Model], sort: str, favorites: set[int]) -> list[Model]:
    """models kommt nach Anlagedatum sortiert (neueste zuerst); bei Gleichstand gilt A–Z."""
    if sort == "neu":
        return models
    models = sorted(models, key=_title_sort_key)
    if sort == "favoriten":
        models.sort(key=lambda m: m.id not in favorites)
    elif sort == "gedruckt":
        last = dict(session.execute(select(Print.model_id, func.max(Print.printed_on)).group_by(Print.model_id)).all())
        models.sort(key=lambda m: last.get(m.id, date.min), reverse=True)
    elif sort == "oft":
        count = dict(session.execute(
            select(Print.model_id, func.count()).where(Print.result != "fehl").group_by(Print.model_id)
        ).all())
        models.sort(key=lambda m: count.get(m.id, 0), reverse=True)
    return models


def _favorite_ids(session: Session, request: Request) -> set[int]:
    return set(session.scalars(select(Favorite.model_id).where(Favorite.user_id == (_viewer_id(request) or 0))).all())


FILTER_COOKIE = "uebersicht"
FILTER_COOKIE_AGE = 365 * 24 * 3600


@app.get("/", response_class=HTMLResponse)
def index(
    request: Request,
    session: DbSession,
    q: str = "",
    tag: Annotated[list[str], Query()] = [],  # noqa: B006
    status: str = "",
    sort: str = "az",
    notags: str = "",
    privat: str = "",
    filament: str = "",
    favorit: str = "",
):
    # Zuletzt gewählte Filter merken: "/" ohne Parameter (Logo, „Zur Übersicht“,
    # nach dem Löschen) stellt sie wieder her. Links innerhalb der Übersicht
    # tragen immer mindestens sort=…, setzen also bewusst neu.
    query = request.url.query
    if not query:
        saved = request.cookies.get(FILTER_COOKIE, "")
        if saved:
            return RedirectResponse("/?" + saved, status_code=303)
    _purge_expired(session)
    models = session.scalars(
        select(Model)
        .where(_visible(request))
        .options(selectinload(Model.tags), selectinload(Model.files))
        .order_by(Model.created_at.desc(), Model.id.desc())
    ).all()
    # Wer private Modelle bei sich ausgeblendet hat, sieht hier nur, wie viele es sind
    show_private = request.state.user is None or request.state.user.show_private
    hidden_private = 0 if show_private else sum(1 for m in models if m.is_private)
    if hidden_private:
        models = [m for m in models if not m.is_private]
    total = len(models)
    if sort not in SORTS:
        sort = "az"
    favorites = _favorite_ids(session, request)
    models = _sorted_models(session, models, sort, favorites)
    words = [w.replace("+", " ").replace("_", " ") for w in _norm(q).split()]
    selected = {tag_key(t) for t in tag if t.strip()}
    untagged_only = bool(notags) and not selected
    if words:
        models = [m for m in models if _matches(m, words)]
    if selected:
        models = [m for m in models if selected <= {t.key for t in m.tags}]
    if status:
        models = [m for m in models if m.status == status]
    filament = filament.strip().upper()
    filament_counts: dict[str, int] = {}
    for m in models:  # Zählung vor dem Filament-Filter, damit man umschalten kann
        for f in m.filament_list:
            filament_counts[f] = filament_counts.get(f, 0) + 1
    if filament:
        models = [m for m in models if filament in m.filament_list]
    private_only = bool(privat) and show_private  # der gemerkte Filter kann von vor dem Ausblenden stammen
    private_count = sum(1 for m in models if m.is_private)
    if private_only:
        models = [m for m in models if m.is_private]
    favorites_only = bool(favorit)
    favorite_count = sum(1 for m in models if m.id in favorites)
    if favorites_only:
        models = [m for m in models if m.id in favorites]
    untagged = sum(1 for m in models if not m.tags)
    if untagged_only:
        models = [m for m in models if not m.tags]

    counts: dict[str, list] = {}
    for m in models:
        for t in m.tags:
            counts.setdefault(t.key, [t.name, 0])[1] += 1
    all_tags = session.scalars(select(Tag).order_by(func.lower(Tag.name))).all()
    facets = [
        {"name": t.name, "key": t.key, "count": counts.get(t.key, [t.name, 0])[1], "selected": t.key in selected}
        for t in all_tags
        if t.key in counts or t.key in selected
    ]
    thumbs = thumbnail_ids()
    previews = {m.id for m in models if _has_preview(m, thumbs)}
    response = templates.TemplateResponse(
        request,
        "index.html",
        {
            "models": models,
            "total": total,
            "previews": previews,
            "facets": facets,
            "q": q,
            "selected_tags": [t for t in tag if t.strip()],
            "status": status,
            "statuses": STATUSES,
            "filament": filament,
            "filament_facets": sorted(filament_counts.items(), key=lambda kv: (-kv[1], kv[0])),
            "notags": untagged_only,
            "untagged": untagged,
            "private_only": private_only,
            "private_count": private_count,
            "hidden_private": hidden_private,
            "favorites": favorites,
            "favorites_only": favorites_only,
            "favorite_count": favorite_count,
            "filtered": bool(
                words or selected or status or filament or untagged_only or private_only or favorites_only
            ),
            "sort": sort,
            "sorts": SORTS,
            "producers": _producers(session, request),
        },
    )
    response.set_cookie(FILTER_COOKIE, query, max_age=FILTER_COOKIE_AGE, httponly=True, samesite="lax")
    return response


VIEWABLE = {".stl", ".3mf", ".obj"}


def _first_image(model: Model) -> File | None:
    images = [f for f in model.files if f.kind == "image" and not f.filename.lower().endswith(".svg")]
    return images[0] if images else None


def _cover_file(model: Model) -> tuple[File, str] | None:
    """Datei und ggf. Bildname in der 3MF zum gewählten Vorschaubild (None: keins oder Datei fehlt)."""
    kind, _, rest = model.cover.partition(":")
    file_id, _, name = rest.partition(":")
    if kind not in ("file", "3mf"):
        return None
    file = next((f for f in model.files if str(f.id) == file_id), None)
    return (file, name) if file else None


def _has_preview(model: Model, thumbs: set[int] | None = None) -> bool:
    if model.cover.startswith("ansicht:") or _cover_file(model) or _first_image(model):
        return True
    return has_thumbnail(model.id) if thumbs is None else model.id in thumbs


def _set_cover(session: Session, model: Model, cover: str) -> None:
    model.cover = cover
    session.commit()
    if not cover.startswith("ansicht:"):
        delete_snapshot(model.id)
    if not _has_preview(model):
        _try_3mf_thumbnail(model)


def _try_3mf_thumbnail(model: Model) -> bool:
    for f in model.files:
        if f.filename.lower().endswith(".3mf"):
            data = extract_3mf_thumbnail(absolute_path(f.stored_path))
            if data:
                save_thumbnail(model.id, data)
                return True
    return False


def _primary_3mf(model: Model) -> File | None:
    files = [f for f in model.files if f.filename.lower().endswith(".3mf")]
    return files[0] if files else None


def _looks_generated(title: str, model: Model) -> bool:
    """Titel stammt noch aus einem Dateinamen (Upload/Import), wurde also nicht von Hand vergeben."""
    candidates = set()
    for f in model.model_files:
        stem = Path(f.filename).stem
        candidates.update({stem, clean_title(stem), re.sub(r" \(\d+\)$", "", stem)})
        candidates.add(clean_title(re.sub(r" \(\d+\)$", "", stem)))
    if model.source_path:
        candidates.add(clean_title(Path(model.source_path).stem))
        candidates.add(clean_title(Path(model.source_path).name))
    norm = lambda t: unicodedata.normalize("NFC", t).strip().lower()
    return norm(title) in {norm(c) for c in candidates} or title.strip() in ("", "Ohne Titel")


def _apply_3mf_meta(
    session: Session, model: Model, *, replace_title: bool, replace_filaments: bool = False
) -> bool:
    """Titel, Beschreibung und Filamenttyp aus der 3MF übernehmen.

    Der Titel wird nur ersetzt, wenn replace_title gesetzt ist; die Beschreibung nur,
    wenn sie leer ist, die Filamente nur, wenn noch keine eingetragen sind
    (oder replace_filaments gesetzt ist). Gibt True zurück, wenn sich etwas geändert hat.
    """
    file = _primary_3mf(model)
    if file is None:
        return False
    try:
        meta = read_3mf_meta(absolute_path(file.stored_path))
    except ValueError:
        return False
    changed = False
    if replace_title and meta.title and meta.title != model.title:
        model.title = unicodedata.normalize("NFC", meta.title)[:300]
        changed = True
    if not model.description.strip() and meta.description:
        model.description = meta.description
        changed = True
    if meta.license and not model.license:
        model.license = meta.license
        changed = True
    if meta.filaments and (replace_filaments or not model.filaments):
        value = join_filaments(meta.filaments)
        if value != model.filaments:
            model.filaments = value
            changed = True
    return changed


@app.get("/models/new", response_class=HTMLResponse)
def new_model(request: Request, session: DbSession):
    all_tags = _tag_names(session, request)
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
    private: Annotated[str, Form()] = "",
    source_url: Annotated[str, Form()] = "",
    license: Annotated[str, Form()] = "",
    files: list[UploadFile] | None = None,
):
    uploads = [f for f in (files or []) if f.filename]
    title = title.strip()
    auto_title = not title
    if not title and uploads:
        title = Path(uploads[0].filename).stem
    error = None
    if not uploads:
        error = "Bitte mindestens eine Datei auswählen."
    elif status not in STATUSES:
        error = "Unbekannter Status."
    elif _clean_url(source_url) is None:
        error = BAD_URL
    if error:
        all_tags = _tag_names(session, request)
        form = {
            "title": title, "description": description, "tags": tags, "status": status, "private": bool(private),
            "source_url": source_url, "license": license,
        }
        return templates.TemplateResponse(
            request,
            "new.html",
            {"statuses": STATUSES, "all_tags": all_tags, "error": error, "form": form},
            status_code=400,
        )

    model = _save_model(
        session, title, description, tags, status, uploads,
        private_owner_id=_private_owner(request, private), auto_title=auto_title,
        created_by_id=_viewer_id(request), source_url=_clean_url(source_url), license=license,
    )
    return RedirectResponse(f"/models/{model.uuid}", status_code=303)


BAD_URL = "Die Quelle muss ein Link sein, z. B. https://makerworld.com/…"


def _clean_url(raw: str) -> str | None:
    """Link zur Quelle prüfen: nur http(s), ohne Schema wird https ergänzt. None = kein gültiger Link."""
    url = raw.strip()
    if not url:
        return ""
    if "://" not in url:
        url = "https://" + url
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or "." not in host or re.search(r"\s", url) or len(url) > 1000:
        return None
    return url


def _add_file(model: Model, upload: UploadFile) -> File:
    stored_path, size, digest = store_file(model.id, upload.filename, upload.file)
    file = File(
        filename=Path(stored_path).name,
        stored_path=stored_path,
        size=size,
        kind=file_kind(upload.filename),
        sha256=digest,
    )
    model.files.append(file)
    return file


def _known_model_uuids(session: Session, digests: list[str]) -> dict[str, str]:
    """Prüfsumme -> UUID eines Modells, das eine Datei mit diesem Inhalt schon hat."""
    if not digests:
        return {}
    rows = session.execute(
        select(File.sha256, Model.uuid)
        .join(Model, Model.id == File.model_id)
        .where(File.sha256.in_(digests), Model.deleted_at.is_(None))
    ).all()
    return {digest: model_uuid for digest, model_uuid in rows}


def _save_model(
    session: Session,
    title: str,
    description: str,
    tags: str,
    status: str,
    uploads: list[UploadFile],
    source_path: str | None = None,
    private_owner_id: int | None = None,
    auto_title: bool = False,
    created_by_id: int | None = None,
    source_url: str = "",
    license: str = "",
) -> Model:
    model = Model(
        title=unicodedata.normalize("NFC", title)[:300],
        description=description.strip(),
        status=status,
        source_path=source_path,
        private_owner_id=private_owner_id,
        created_by_id=created_by_id,
        source_url=source_url,
        license=" ".join(license.split())[:200],
    )
    model.tags = get_or_create_tags(session, parse_tags(tags))
    session.add(model)
    session.flush()  # ID für den Ablageordner
    for upload in uploads:
        _add_file(model, upload)
    _apply_3mf_meta(session, model, replace_title=auto_title)
    session.commit()
    estimates.wake()
    if not _first_image(model):
        _try_3mf_thumbnail(model)
    return model


# --- Ordner-Import -----------------------------------------------------------


@app.get("/import", response_class=HTMLResponse)
def import_page(request: Request, msg: str = ""):
    _require_admin(request)
    return templates.TemplateResponse(request, "import.html", {"msg": msg})


@app.post("/import/3mf-daten")
def backfill_3mf_meta(request: Request, session: DbSession):
    """Vorhandene Modelle um Titel, Beschreibung und Filamenttyp aus ihrer 3MF ergänzen.

    Von Hand vergebene Titel und Beschreibungen bleiben unverändert.
    """
    _require_admin(request)
    models = session.scalars(
        select(Model)
        .where(Model.deleted_at.is_(None))
        .options(selectinload(Model.files), selectinload(Model.tags))
    ).all()
    changed = 0
    for model in models:
        if _apply_3mf_meta(session, model, replace_title=_looks_generated(model.title, model)):
            changed += 1
    session.commit()
    msg = f"{changed} Modelle aus ihren 3MF-Dateien ergänzt." if changed else "Keine Modelle zu ergänzen."
    return RedirectResponse("/import?msg=" + quote(msg), status_code=303)


class PlanRequest(BaseModel):
    paths: list[str]
    bundles: list[str] | None = None
    renames: str = ""


@app.post("/api/import/plan")
def import_plan(request: Request, body: PlanRequest, session: DbSession):
    _require_admin(request)
    plan = plan_import(body.paths, bundles=body.bundles, renames=parse_renames(body.renames))
    existing = set(
        session.scalars(select(Model.source_path).where(Model.source_path.is_not(None), Model.deleted_at.is_(None))).all()
    )
    data = plan.as_dict()
    for m in data["models"]:
        m["exists"] = m["source_path"] in existing
    return data


@app.post("/api/import/model")
def import_model(
    request: Request,
    session: DbSession,
    source_path: Annotated[str, Form()],
    title: Annotated[str, Form()],
    tags: Annotated[str, Form()] = "",
    status: Annotated[str, Form()] = "",
    private: Annotated[str, Form()] = "",
    files: list[UploadFile] | None = None,
):
    _require_admin(request)
    uploads = [f for f in (files or []) if f.filename]
    if not uploads:
        return JSONResponse({"error": "Keine Dateien"}, status_code=400)
    if status not in STATUSES:
        return JSONResponse({"error": "Unbekannter Status"}, status_code=400)
    existing = session.scalar(select(Model).where(Model.source_path == source_path))
    if existing is not None and existing.deleted_at is not None:
        # Liegt im Papierkorb: neu importieren und den (eindeutigen) Pfad dafür freigeben
        existing.source_path = None
        session.flush()
    elif existing is not None:
        return {"id": existing.uuid, "skipped": True, "reason": "path"}
    # Gleicher Inhalt schon vorhanden (z. B. Datei verschoben oder umbenannt)?
    model_uploads = [u for u in uploads if file_kind(u.filename) == "model"] or uploads
    digests = [sha256_of(u.file) for u in model_uploads]
    known = _known_model_uuids(session, digests)
    if digests and all(d in known for d in digests):
        return {"id": known[digests[0]], "skipped": True, "reason": "content"}
    model = _save_model(
        session, title.strip() or "Ohne Titel", "", tags, status, uploads, source_path,
        _private_owner(request, private), auto_title=True, created_by_id=_viewer_id(request),
        source_url=thingiverse_url(source_path),
    )
    return {"id": model.uuid, "skipped": False, "reason": None}


def _get_model(session: Session, model_uuid: str, request: Request) -> Model:
    model = session.scalar(select(Model).where(Model.uuid == model_uuid))
    if model is None or not _can_see(request, model):
        raise HTTPException(404, "Modell nicht gefunden")
    return model


def _get_editable_model(session: Session, model_uuid: str, request: Request) -> Model:
    model = _get_model(session, model_uuid, request)
    if not _can_edit(request, model):
        raise HTTPException(403, "Nur wer das Modell hinzugefügt hat und Admins dürfen es ändern")
    return model


def _remove_file(file: File) -> None:
    try:
        absolute_path(file.stored_path).unlink(missing_ok=True)
    except ValueError:
        pass


def _delete_orphan_tags(session: Session) -> None:
    for tag in session.scalars(select(Tag)).all():
        if not tag.models:
            session.delete(tag)


@app.get("/models/{model_uuid}/edit", response_class=HTMLResponse)
def edit_model(model_uuid: str, request: Request, session: DbSession):
    model = _get_editable_model(session, model_uuid, request)
    all_tags = _tag_names(session, request)
    return templates.TemplateResponse(
        request,
        "edit.html",
        {"model": model, "statuses": STATUSES, "all_tags": all_tags, "error": None},
    )


async def _sent_fields(request: Request) -> set[str]:
    """Namen der abgeschickten Formularfelder.

    FastAPI behandelt ein geleertes Feld wie ein fehlendes. Nur so lässt sich „leeren“ von „nicht ändern“ unterscheiden.
    """
    return set(await request.form())


@app.post("/models/{model_uuid}/edit", response_class=HTMLResponse)
def update_model(
    model_uuid: str,
    request: Request,
    session: DbSession,
    sent: Annotated[set[str], Depends(_sent_fields)],
    title: Annotated[str, Form()] = "",
    description: Annotated[str, Form()] = "",
    tags: Annotated[str, Form()] = "",
    status: Annotated[str, Form()] = "",
    filaments: Annotated[str, Form()] = "",
    source_url: Annotated[str, Form()] = "",
    license: Annotated[str, Form()] = "",
    grams: Annotated[str, Form()] = "",
    remove_files: Annotated[list[int], Form()] = [],  # noqa: B006
    private: Annotated[str, Form()] = "",
    files: list[UploadFile] | None = None,
):
    model = _get_editable_model(session, model_uuid, request)
    uploads = [f for f in (files or []) if f.filename]
    remaining = [f for f in model.files if f.id not in remove_files]
    error = None
    if not title.strip():
        error = "Bitte einen Titel angeben."
    elif status not in STATUSES:
        error = "Unbekannter Status."
    elif not remaining and not uploads:
        error = "Ein Modell braucht mindestens eine Datei."
    elif _clean_url(source_url) is None:
        error = BAD_URL
    if error is None:
        try:
            grams_manual = _parse_grams(grams) or None
        except HTTPException as exc:
            error = exc.detail
    if error:
        all_tags = _tag_names(session, request)
        return templates.TemplateResponse(
            request,
            "edit.html",
            {"model": model, "statuses": STATUSES, "all_tags": all_tags, "error": error},
            status_code=400,
        )
    model.title = unicodedata.normalize("NFC", title.strip())[:300]
    model.description = description.strip()
    newly_printed = status == "gedruckt" and model.status != "gedruckt"
    model.status = status
    if "filaments" in sent:
        model.filaments = join_filaments(filaments.split(","))
    if "source_url" in sent:
        model.source_url = _clean_url(source_url)
    if "license" in sent:
        model.license = " ".join(license.split())[:200]
    if "grams" in sent:
        model.grams_manual = grams_manual
    if request.state.user is not None:
        model.private_owner_id = _private_owner(request, private)
    model.tags = get_or_create_tags(session, parse_tags(tags))
    for f in list(model.files):
        if f.id in remove_files:
            chosen = _cover_file(model)
            if chosen and chosen[0] is f:
                model.cover = ""  # gewähltes Vorschaubild entfällt mit der Datei
            _remove_file(f)
            model.files.remove(f)
    for upload in uploads:
        _add_file(model, upload)
    session.flush()
    _delete_orphan_tags(session)
    session.commit()
    estimates.wake()
    if not _has_preview(model):
        _try_3mf_thumbnail(model)
    if newly_printed and _print_spools(session, request):
        # Vielleicht liegt der Druck lange zurück: hier immer nachfragen statt sofort abzuziehen
        job = _only_job(request, model)
        return RedirectResponse(f"/models/{model.uuid}/gedruckt" + (f"?auftrag={job.id}" if job else ""), status_code=303)
    return RedirectResponse(f"/models/{model.uuid}", status_code=303)


@app.post("/models/{model_uuid}/3mf-daten")
def apply_3mf_meta(model_uuid: str, session: DbSession, request: Request):
    """Titel und Beschreibung aus der 3MF übernehmen, auch wenn schon etwas eingetragen ist."""
    model = _get_editable_model(session, model_uuid, request)
    file = _primary_3mf(model)
    if file is not None:
        meta = read_3mf_meta(absolute_path(file.stored_path))
        if meta.description:
            model.description = ""
        _apply_3mf_meta(session, model, replace_title=True, replace_filaments=True)
        session.commit()
    return RedirectResponse(f"/models/{model.uuid}", status_code=303)


@app.post("/models/{model_uuid}/slicen")
def slice_now(model_uuid: str, session: DbSession, request: Request):
    """Alle Dateien des Modells neu slicen, vor dem übrigen Bestand. Die bisherigen Werte bleiben solange stehen."""
    model = _get_editable_model(session, model_uuid, request)
    if not slicing.available():
        raise HTTPException(409, "OrcaSlicer ist auf dem Server nicht installiert")
    for f in model.files:
        f.grams_state = ""
    session.commit()
    estimates.prioritize(model.id)
    return RedirectResponse(f"/models/{model.uuid}?slicen=1#filamentmenge", status_code=303)


FAILED_STATES = ("fehler", "speicher")


def _slice_counts(session: Session, request: Request) -> dict:
    """Stand über alle Dateien. Private Modelle anderer Benutzer zählen mit, werden aber nicht genannt."""
    states = dict(session.execute(
        select(File.grams_state, func.count())
        .join(Model, Model.id == File.model_id)
        .where(estimates.sliceable(), Model.deleted_at.is_(None))
        .group_by(File.grams_state)
    ).all())
    total, pending = sum(states.values()), states.get("", 0)
    failed = sum(states.get(state, 0) for state in FAILED_STATES)
    text = f"{total - pending} von {total} Dateien fertig"
    text += f", {pending} offen" if pending else ""
    text += f", {failed} nicht berechenbar" if failed else ""
    running = ""
    if job := estimates.current():
        file = session.get(File, job[0])
        name = file.filename if file and _can_see(request, file.model) else "eine private Datei"
        running = f"Gerade in Arbeit: {name}, seit " + (f"{job[1] // 60} Min." if job[1] >= 60 else f"{job[1]} Sek.")
    return {
        "total": total, "pending": pending, "failed": failed, "text": text + ".", "running": running,
        "badge": _slice_badge(pending, failed),
    }


def _slice_badge(pending: int, failed: int) -> dict:
    """Zahl neben „Slicing“ im Menü: rot = Fehler, sonst gelb = Warteschlange. count 0 = keine Zahl."""
    if not slicing.available():
        pending = 0  # ohne OrcaSlicer wird die Warteschlange nie kürzer
    title = ", ".join([f"{failed} nicht berechenbar"] * bool(failed) + [f"{pending} in der Warteschlange"] * bool(pending))
    return {"count": failed or pending, "kind": "error" if failed else "waiting", "title": title}


def _menu_slice_badge(request: Request) -> dict:
    with open_session() as session:
        return _slice_counts(session, request)["badge"]


templates.env.globals["slice_badge"] = _menu_slice_badge


@app.get("/slicen", response_class=HTMLResponse)
def slicing_page(request: Request, session: DbSession, msg: str = ""):
    _require_admin(request)
    failed = session.scalars(
        select(File)
        .join(Model, Model.id == File.model_id)
        .where(File.grams_state.in_(FAILED_STATES), _visible(request))
        .order_by(func.lower(Model.title), File.filename)
    ).all()
    return templates.TemplateResponse(
        request,
        "slicing.html",
        {"counts": _slice_counts(session, request), "failed": failed, "available": slicing.available(), "msg": msg},
    )


@app.post("/slicen")
def slice_all(request: Request, session: DbSession, nur_fehler: Annotated[str, Form()] = ""):
    """Alle Dateien (oder nur die fehlgeschlagenen) neu einreihen; die bisherigen Werte bleiben solange stehen."""
    _require_admin(request)
    if not slicing.available():
        raise HTTPException(409, "OrcaSlicer ist auf dem Server nicht installiert")
    query = update(File).where(estimates.sliceable()).values(grams_state="")
    if nur_fehler:
        query = query.where(File.grams_state.in_(FAILED_STATES))
    session.execute(query)
    session.commit()
    estimates.wake()
    msg = "Fehlgeschlagene Dateien werden neu gesliced." if nur_fehler else "Alle Dateien werden neu gesliced."
    return RedirectResponse("/slicen?msg=" + quote(msg), status_code=303)


@app.get("/api/slicen")
def api_slice_counts(request: Request, session: DbSession):
    _require_admin(request)
    return _slice_counts(session, request)


@app.get("/api/models/{model_uuid}/slicen")
def slice_state(model_uuid: str, session: DbSession, request: Request):
    model = _get_model(session, model_uuid, request)
    return {"pending": sum(f.grams_state == "" for f in model.gram_files)}


@app.post("/models/{model_uuid}/thumbnail/reset")
def reset_thumbnail(model_uuid: str, session: DbSession, request: Request):
    model = _get_editable_model(session, model_uuid, request)
    model.cover = ""
    session.commit()
    delete_snapshot(model.id)
    delete_thumbnail(model.id)
    return RedirectResponse(f"/models/{model.uuid}", status_code=303)


@app.get("/models/{model_uuid}/delete", response_class=HTMLResponse)
def confirm_delete(model_uuid: str, request: Request, session: DbSession):
    model = _get_editable_model(session, model_uuid, request)
    return templates.TemplateResponse(request, "delete.html", {"model": model, "days": TRASH_DAYS})


@app.post("/models/{model_uuid}/delete")
def delete_model(model_uuid: str, session: DbSession, request: Request):
    """In den Papierkorb legen; Dateien, Tags und Druckprotokoll bleiben bis zum endgültigen Löschen erhalten."""
    model = _get_editable_model(session, model_uuid, request)
    model.deleted_at = datetime.now(timezone.utc)
    session.commit()
    return RedirectResponse("/", status_code=303)


# --- Papierkorb ------------------------------------------------------------------


def _purge(session: Session, models: list[Model]) -> None:
    """Modelle samt Dateien endgültig löschen."""
    ids = [m.id for m in models]
    for model in models:
        # Das Filament ist verbraucht, auch wenn der Eintrag mit dem Modell verschwindet
        for usage in (u for entry in model.prints for u in entry.usages if u.spool):
            usage.spool.start_grams -= usage.grams
        session.delete(model)
    session.flush()
    _delete_orphan_tags(session)
    session.commit()
    for model_id in ids:
        shutil.rmtree(files_dir() / str(model_id), ignore_errors=True)
        delete_thumbnail(model_id)
        delete_snapshot(model_id)


def _purge_expired(session: Session) -> None:
    limit = datetime.now(timezone.utc) - timedelta(days=TRASH_DAYS)
    expired = session.scalars(select(Model).where(Model.deleted_at < limit)).all()
    if not expired:
        return
    try:
        _purge(session, expired)
    except StaleDataError:  # eine gleichzeitige Anfrage hat schon aufgeräumt
        session.rollback()


def _trash(session: Session, request: Request) -> list[Model]:
    """Modelle im Papierkorb, die der Benutzer wiederherstellen oder löschen darf."""
    models = session.scalars(
        select(Model)
        .where(Model.deleted_at.is_not(None), _allowed(request))
        .options(selectinload(Model.files))
        .order_by(Model.deleted_at.desc(), Model.id.desc())
    ).all()
    return [m for m in models if _can_edit(request, m)]


def _get_trashed(session: Session, model_uuid: str, request: Request) -> Model:
    model = session.scalar(select(Model).where(Model.uuid == model_uuid))
    if model is None or model.deleted_at is None or not _can_see(request, model, trashed=True):
        raise HTTPException(404, "Modell nicht gefunden")
    if not _can_edit(request, model):
        raise HTTPException(403, "Nur wer das Modell hinzugefügt hat und Admins dürfen es ändern")
    return model


@app.get("/papierkorb", response_class=HTMLResponse)
def trash_page(request: Request, session: DbSession, msg: str = ""):
    _purge_expired(session)
    models = _trash(session, request)
    thumbs = thumbnail_ids()
    previews = {m.id for m in models if _has_preview(m, thumbs)}
    return templates.TemplateResponse(
        request, "trash.html", {"models": models, "previews": previews, "days": TRASH_DAYS, "msg": msg}
    )


@app.post("/papierkorb/leeren")
def empty_trash(request: Request, session: DbSession):
    models = _trash(session, request)
    _purge(session, models)
    return RedirectResponse("/papierkorb?msg=" + quote("Der Papierkorb ist geleert."), status_code=303)


@app.post("/papierkorb/{model_uuid}/wiederherstellen")
def restore_model(model_uuid: str, request: Request, session: DbSession):
    model = _get_trashed(session, model_uuid, request)
    model.deleted_at = None
    session.commit()
    return RedirectResponse(f"/models/{model.uuid}", status_code=303)


@app.post("/papierkorb/{model_uuid}/loeschen")
def purge_model(model_uuid: str, request: Request, session: DbSession):
    model = _get_trashed(session, model_uuid, request)
    title = model.title
    _purge(session, [model])
    return RedirectResponse("/papierkorb?msg=" + quote(f"„{title}“ ist endgültig gelöscht."), status_code=303)


@app.get("/papierkorb/{model_uuid}/vorschau")
def trash_preview(model_uuid: str, request: Request, session: DbSession):
    return _preview_response(_get_trashed(session, model_uuid, request))


# --- Tags ----------------------------------------------------------------------


def _tag_counts(session: Session, request: Request) -> list[dict]:
    """Tags mit Anzahl sichtbarer Modelle. Tags, die nur an fremden privaten Modellen hängen, bleiben verborgen."""
    visible = (
        select(model_tags.c.tag_id, func.count().label("n"))
        .join(Model, Model.id == model_tags.c.model_id)
        .where(_visible(request))
        .group_by(model_tags.c.tag_id)
        .subquery()
    )
    used = select(model_tags.c.tag_id).distinct().scalar_subquery()
    rows = session.execute(
        select(Tag.id, Tag.name, func.coalesce(visible.c.n, 0))
        .outerjoin(visible, visible.c.tag_id == Tag.id)
        .where(or_(visible.c.n.is_not(None), Tag.id.not_in(used)))
        .order_by(func.lower(Tag.name))
    ).all()
    return [{"id": r[0], "name": r[1], "count": r[2]} for r in rows]


def _tag_names(session: Session, request: Request) -> list[str]:
    return [t["name"] for t in _tag_counts(session, request)]


@app.get("/api/tags")
def api_tags(session: DbSession, request: Request):
    return {"tags": _tag_counts(session, request)}


class TagsBody(BaseModel):
    tags: list[str]


@app.post("/api/models/{model_uuid}/tags")
def api_set_tags(model_uuid: str, body: TagsBody, session: DbSession, request: Request):
    model = _get_editable_model(session, model_uuid, request)
    model.tags = get_or_create_tags(session, parse_tags(",".join(body.tags)))
    session.flush()
    _delete_orphan_tags(session)
    session.commit()
    return {"tags": [t.name for t in model.tags]}


class BulkBody(BaseModel):
    ids: list[str]  # UUIDs der Modelle
    add_tags: list[str] = []
    remove_tags: list[str] = []
    status: str | None = None
    private: bool | None = None


@app.post("/api/models/bulk")
def api_bulk(body: BulkBody, session: DbSession, request: Request):
    if body.status is not None and body.status not in STATUSES:
        raise HTTPException(400, "Unbekannter Status")
    visible = session.scalars(select(Model).where(Model.uuid.in_(body.ids), _visible(request))).all()
    models = [m for m in visible if _can_edit(request, m)]
    add = get_or_create_tags(session, parse_tags(",".join(body.add_tags)))
    remove = {tag_key(t) for t in body.remove_tags}
    for model in models:
        current = [t for t in model.tags if t.key not in remove]
        for tag in add:
            if tag not in current:
                current.append(tag)
        model.tags = current
        if body.status is not None:
            model.status = body.status
        if body.private is not None and request.state.user is not None:
            model.private_owner_id = _private_owner(request, body.private)
    session.flush()
    _delete_orphan_tags(session)
    session.commit()
    return {"updated": len(models), "skipped": len(visible) - len(models)}


class FavoriteBody(BaseModel):
    favorite: bool


@app.post("/api/models/{model_uuid}/favorit")
def api_favorite(model_uuid: str, body: FavoriteBody, session: DbSession, request: Request):
    """Persönlichen Favoriten setzen oder entfernen (darf jeder, der das Modell sieht)."""
    model = _get_model(session, model_uuid, request)
    key = (model.id, _viewer_id(request) or 0)
    current = session.get(Favorite, key)
    if body.favorite and current is None:
        session.add(Favorite(model_id=key[0], user_id=key[1]))
    elif not body.favorite and current is not None:
        session.delete(current)
    try:
        session.commit()
    except (IntegrityError, StaleDataError):  # Doppelklick: der andere Aufruf war schneller
        session.rollback()
    return {"favorite": body.favorite}


class MergeBody(BaseModel):
    ids: list[str]  # UUIDs der Modelle
    target_id: str


@app.post("/api/models/merge")
def api_merge(body: MergeBody, session: DbSession, request: Request):
    """Führt mehrere Modelle zu einem zusammen (Dateien, Tags, Beschreibungen)."""
    ids = list(dict.fromkeys(body.ids))
    if body.target_id not in ids or len(ids) < 2:
        raise HTTPException(400, "Mindestens zwei Modelle inkl. Ziel auswählen")
    target = _get_editable_model(session, body.target_id, request)
    sources = [
        m for m in session.scalars(select(Model).where(Model.uuid.in_(ids), _visible(request))).all() if m.id != target.id
    ]
    if not all(_can_edit(request, m) for m in sources):
        raise HTTPException(403, "Zusammenführen nur mit Modellen, die du ändern darfst")
    descriptions = [target.description] if target.description else []
    for src in sources:
        for f in list(src.files):
            f.stored_path = move_stored_file(f.stored_path, target.id)
            f.filename = Path(f.stored_path).name
            f.model = target
        for tag in src.tags:
            if tag not in target.tags:
                target.tags.append(tag)
        if src.description and src.description not in descriptions:
            descriptions.append(src.description)
        if not target.status and src.status:
            target.status = src.status
        target.filaments = join_filaments(target.filament_list + src.filament_list)
        target.source_url = target.source_url or src.source_url
        target.license = target.license or src.license
        target.grams_manual = None  # gilt nur für die bisherigen Dateien; danach zählt die Summe der Teile
        for entry in list(src.prints):
            if entry.photo_path:
                entry.photo_path = move_stored_file(entry.photo_path, target.id)
            entry.model = target
        for job in list(src.jobs):
            job.model = target
        for user_id in session.scalars(select(Favorite.user_id).where(Favorite.model_id == src.id)).all():
            session.merge(Favorite(model_id=target.id, user_id=user_id))
        session.flush()
        session.delete(src)
        delete_thumbnail(src.id)
        delete_snapshot(src.id)
        shutil.rmtree(files_dir() / str(src.id), ignore_errors=True)
    target.description = "\n\n".join(descriptions)
    session.commit()
    if not _has_preview(target):
        _try_3mf_thumbnail(target)
    return {"id": target.uuid}


@app.get("/tags", response_class=HTMLResponse)
def tags_page(request: Request, session: DbSession, msg: str = ""):
    return templates.TemplateResponse(
        request, "tags.html", {"tags": _tag_counts(session, request), "msg": msg}
    )


@app.post("/tags/{tag_id}/rename")
def rename_tag(tag_id: int, request: Request, session: DbSession, name: Annotated[str, Form()] = ""):
    _require_admin(request)  # betrifft auch Modelle anderer Benutzer
    tag = session.get(Tag, tag_id)
    if tag is None or tag_id not in {t["id"] for t in _tag_counts(session, request)}:
        raise HTTPException(404, "Tag nicht gefunden")
    new_name = " ".join(unicodedata.normalize("NFC", name).split())[:100]
    if not new_name:
        return RedirectResponse("/tags?msg=" + quote("Bitte einen Namen angeben."), status_code=303)
    key = tag_key(new_name)
    other = session.scalar(select(Tag).where(Tag.key == key, Tag.id != tag.id))
    if other is not None:
        # Zusammenführen: alle Modelle bekommen den vorhandenen Tag
        for model in list(tag.models):
            if other not in model.tags:
                model.tags.append(other)
            model.tags.remove(tag)
        session.delete(tag)
        msg = f"„{tag.name}“ wurde mit „{other.name}“ zusammengeführt."
    else:
        msg = f"„{tag.name}“ heißt jetzt „{new_name}“."
        tag.name, tag.key = new_name, key
    session.commit()
    return RedirectResponse("/tags?msg=" + quote(msg), status_code=303)


@app.post("/tags/{tag_id}/delete")
def delete_tag(tag_id: int, request: Request, session: DbSession):
    _require_admin(request)  # betrifft auch Modelle anderer Benutzer
    tag = session.get(Tag, tag_id)
    if tag is None or tag_id not in {t["id"] for t in _tag_counts(session, request)}:
        raise HTTPException(404, "Tag nicht gefunden")
    name = tag.name
    session.delete(tag)
    session.commit()
    return RedirectResponse("/tags?msg=" + quote(f"„{name}“ wurde gelöscht."), status_code=303)


@app.get("/models/{model_uuid}", response_class=HTMLResponse)
def model_detail(model_uuid: str, request: Request, session: DbSession):
    model = _get_model(session, model_uuid, request)
    viewable = [f for f in model.files if Path(f.filename).suffix.lower() in VIEWABLE]
    images = [f for f in model.files if f.kind == "image"]
    embedded = []
    slices = []
    for f in model.files:
        if f.filename.lower().endswith(".3mf"):
            for img in list_3mf_images(absolute_path(f.stored_path)):
                embedded.append({
                    "cover": f"3mf:{f.id}:{img['name']}",
                    "url": f"/files/{f.id}/bild?name={quote(img['name'])}",
                    "label": img["label"],
                    "file": f.filename,
                })
            plates = read_3mf_slices(absolute_path(f.stored_path))
            if plates:
                slices.append({
                    "file": f.filename,
                    "plates": plates,
                    "seconds": sum(p.seconds for p in plates),
                    "grams": sum(p.grams for p in plates),
                })
    spools = _spools(session)
    needs = _filament_needs(model)
    digests = [f.sha256 for f in model.files if f.sha256]
    duplicates = []
    if digests:
        rows = session.execute(
            select(File.filename, Model.uuid, Model.title)
            .join(Model, File.model_id == Model.id)
            .where(File.sha256.in_(digests), File.model_id != model.id, _visible(request))
            .order_by(Model.title)
        ).all()
        duplicates = [{"filename": r[0], "model_uuid": r[1], "title": r[2]} for r in rows]
    return templates.TemplateResponse(
        request,
        "detail.html",
        {
            "model": model,
            "viewable": viewable,
            "images": images,
            "embedded": embedded,
            "slices": slices,
            "slicing_available": slicing.available(),
            "needs": needs,
            "costs": _material_costs(model, needs["filaments"], spools),
            "spools": _print_spools(session, request),
            "usage_rows": _suggested_usages(slices, _print_spools(session, request)),
            "stock": _stock(_usable(spools), _producers(session, request, model)),
            "favorite": model.id in _favorite_ids(session, request),
            "printers": _printers(session),
            "only_job": _only_job(request, model),
            "job_rows": _job_rows(model_needs(model)),
            "jobs": [j for j in model.jobs if _can_see_job(request, j)],
            "job_changes": {j.id: job_changes(j) for j in model.jobs},
            "producers": _producers(session, request, model),
            "bound_producer": _bound_producer(model),
            "current_cover": model.cover or (f"file:{_first_image(model).id}" if _first_image(model) else ""),
            "has_3mf": _primary_3mf(model) is not None,
            "primary_3mf": _primary_3mf(model),
            "duplicates": duplicates,
            "needs_thumbnail": not _has_preview(model),
            "today": date.today().isoformat(),
        },
    )


def _filament_needs(model: Model) -> dict:
    """Berechnete Werte aller Dateien des Modells zusammen: je Filament, Einzelteile, Stützmaterial."""
    filaments: dict[tuple, dict] = {}
    parts: list[dict] = []
    support = 0.0
    for file in model.gram_files:
        details = file.estimate
        support += details.get("support", 0)
        parts += details.get("parts", [])
        for used in details.get("filaments", []):
            entry = filaments.setdefault((used["type"], used["color"]), {**used, "grams": 0.0, "meters": 0.0})
            entry["grams"] += used["grams"]
            entry["meters"] += used["meters"]
    return {"filaments": list(filaments.values()), "parts": parts, "support": support}


def _material_costs(model: Model, filaments: list[dict], spools: list[Spool]) -> dict | None:
    """Materialkosten mit dem mittleren Kilopreis der Spulen gleichen Materials (nicht leere zuerst)."""
    needs = Counter()
    for used in filaments:
        needs[used["type"]] += used["grams"]
    if model.grams_manual:
        # Eigener Wert: Anteile der Filamente beibehalten, sonst alles dem eingetragenen Filament zurechnen
        total = sum(needs.values())
        if total:
            needs = Counter({name: grams * model.grams_manual / total for name, grams in needs.items()})
        elif model.filament_list:
            needs = Counter({model.filament_list[0]: model.grams_manual})
    amount, prices, missing = 0.0, [], []
    for name, grams in needs.items():
        priced = [s for s in spools if s.price_per_kg and s.material == name]
        priced = [s for s in priced if not s.empty] or priced
        if not priced:
            missing.append(name)
            continue
        price = sum(s.price_per_kg for s in priced) / len(priced)
        amount += grams / 1000 * price
        prices.append({"type": name, "price": price})
    return {"amount": amount, "prices": prices, "missing": missing} if prices else None


def _suggested_usages(slices: list[dict], spools: list[Spool]) -> list[dict]:
    """Verbrauch laut Slicer als Vorschlag fürs Formular; nur wenn klar ist, welche Platte gedruckt wurde."""
    plates = [p for s in slices for p in s["plates"]]
    if len(plates) != 1:
        return []
    needs = [Need(f["type"], f["color"].upper(), round(f["grams"], 1)) for f in plates[0].filaments if f["grams"]]
    assign_spools(needs, spools)
    return [
        {"spool_id": n.spool.id if n.spool and not n.problem else None, "grams": n.grams, "type": n.type}
        for n in needs
    ]


# --- Druckprotokoll --------------------------------------------------------------

# Kein SVG: Fotos werden direkt ausgeliefert, SVG könnte Skripte enthalten.
PHOTO_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp"}


def _parse_date(raw: str) -> date:
    try:
        return date.fromisoformat(raw.strip())
    except ValueError:
        return date.today()


def _get_print(session: Session, print_id: int, request: Request) -> Print:
    entry = session.get(Print, print_id)
    if entry is None or not _can_see(request, entry.model):
        raise HTTPException(404, "Eintrag nicht gefunden")
    return entry


def _get_editable_print(session: Session, print_id: int, request: Request) -> Print:
    entry = _get_print(session, print_id, request)
    if not _can_edit_print(request, entry):
        raise HTTPException(403, "Nur wer den Druck eingetragen hat und Admins dürfen ihn ändern")
    return entry


def _delete_stored(stored_path: str) -> None:
    if not stored_path:
        return
    try:
        absolute_path(stored_path).unlink(missing_ok=True)
    except ValueError:
        pass


def _fill_print(entry: Print, printed_on: str, result: str, filament: str, note: str, photo: UploadFile | None) -> None:
    """Formularwerte prüfen und übernehmen; ein neues Foto ersetzt das bisherige."""
    if result not in PRINT_RESULTS:
        raise HTTPException(400, "Unbekanntes Ergebnis")
    suffix = Path(photo.filename).suffix.lower() if photo is not None and photo.filename else ""
    if photo is not None and photo.filename and suffix not in PHOTO_EXTENSIONS:
        raise HTTPException(400, "Das Foto muss ein JPG, PNG, GIF oder WebP sein")
    entry.printed_on = _parse_date(printed_on)
    entry.result = result
    entry.filament = join_filaments(filament.split(","))
    entry.note = note.strip()
    if suffix:
        old = entry.photo_path
        entry.photo_path = store_file(entry.model.id, f"druck-{entry.printed_on}{suffix}", photo.file)[0]
        _delete_stored(old)


def _parse_grams(raw: str) -> float:
    try:
        value = float(raw.strip().replace(",", ".") or 0)
    except ValueError:
        value = -1
    if not math.isfinite(value) or not 0 <= value <= 100_000:
        raise HTTPException(400, "Die Menge muss eine Zahl in Gramm sein")
    return value


# Auswahl „nicht abziehen“ bei der Nachfrage nach der Spule
NO_SPOOL = "0"


def _parse_usages(
    session: Session, request: Request, spool_ids: list[str], grams: list[str], used: set[int] = frozenset()
) -> list[tuple[Spool, float]]:
    """Zeilen „Spule + Gramm“ aus dem Formular; Zeilen ohne Spule zählen nicht."""
    if len(spool_ids) != len(grams):
        raise HTTPException(400, "Unvollständige Angaben zu den Spulen")
    result = []
    for spool_id, amount in zip(spool_ids, grams):
        if spool_id in ("", NO_SPOOL):
            continue
        spool = session.get(Spool, int(spool_id)) if spool_id.isdecimal() else None
        if spool is None:
            raise HTTPException(400, "Diese Spule gibt es nicht mehr")
        if _can_produce(request) and not _owns(request, spool.created_by_id) and spool.id not in used:
            raise HTTPException(400, "Diese Spule gehört einem anderen Producer")
        result.append((spool, _parse_grams(amount)))
    return result


def _set_usages(entry: Print, usages: list[tuple[Spool, float]]) -> None:
    # Verbrauch gelöschter Spulen steht nicht im Formular und bleibt deshalb erhalten
    kept = [u for u in entry.usages if u.spool_id is None]
    entry.usages = kept + [SpoolUsage(spool=spool, label=spool.label, grams=grams) for spool, grams in usages]
    for spool, _ in usages:
        spool.sealed = False
    if not entry.filament:
        entry.filament = join_filaments(spool.material for spool, _ in usages)


def _spools(session: Session) -> list[Spool]:
    spools = session.scalars(select(Spool).options(selectinload(Spool.usages))).all()
    return sorted(spools, key=_spool_order)


def _usable(spools: list[Spool]) -> list[Spool]:
    return [s for s in spools if not s.empty]


def _print_spools(session: Session, request: Request, used: set[int] = frozenset()) -> list[Spool]:
    """Spulen, von denen ein Druck abgehen kann: Producer drucken mit ihren eigenen.

    Benutzer haben keine und wählen aus allen. used: Spulen, die beim Druck schon eingetragen sind.
    """
    every = not _can_produce(request)
    return [
        s for s in _spools(session) if s.id in used or (not s.empty and (every or _owns(request, s.created_by_id)))
    ]


def _stock(spools: list[Spool], producers: list[User]) -> list[tuple[User | None, list[Spool]]]:
    """Lager fürs Auftragsformular, je Producer eine Gruppe (ohne Anmeldung eine für alles)."""
    groups = [(p, [s for s in spools if _belongs_to(s, p)]) for p in producers] or [(None, spools)]
    return [(producer, own) for producer, own in groups if own]


def _spool_order(s: Spool) -> tuple:
    """Material, Farbe (Grundton wie in der Filterleiste, dann Farbname), offene vor verpackten, wenig Rest zuerst."""
    return (
        s.material.lower(),
        list(COLOR_GROUPS).index(s.color_group),
        (s.color_name or s.color).lower(),
        s.sealed,
        s.remaining_grams,
        s.id,
    )


def _print_url(entry: Print) -> str:
    return f"/models/{entry.model.uuid}#druck-{entry.id}"


@app.post("/models/{model_uuid}/drucke")
def add_print(
    model_uuid: str,
    request: Request,
    session: DbSession,
    printed_on: Annotated[str, Form()] = "",
    result: Annotated[str, Form()] = "gut",
    filament: Annotated[str, Form()] = "",
    note: Annotated[str, Form()] = "",
    usage_spool: Annotated[list[str], Form()] = [],  # noqa: B006
    usage_grams: Annotated[list[str], Form()] = [],  # noqa: B006
    printer_id: Annotated[str, Form()] = "",
    auftrag: Annotated[str, Form()] = "",
    photo: UploadFile | None = None,
):
    """Druck eintragen: darf jeder, der das Modell sieht. Den Status ändert das nur, wenn er es bearbeiten darf."""
    model = _get_model(session, model_uuid, request)
    job = _parse_job(session, auftrag, request, model)
    usages = _parse_usages(session, request, usage_spool, usage_grams)
    entry = Print(model=model, user_id=_viewer_id(request), printer_id=_parse_printer(session, printer_id))
    _fill_print(entry, printed_on, result, filament, note, photo)
    _set_usages(entry, usages)
    session.add(entry)
    _finish_job(session, job, entry)
    if entry.result != "fehl" and _can_edit(request, model):
        model.status = "gedruckt"
    session.commit()
    return RedirectResponse(_print_url(entry), status_code=303)


@app.post("/models/{model_uuid}/gedruckt")
def quick_print(
    model_uuid: str,
    request: Request,
    session: DbSession,
    printed_on: Annotated[str, Form()] = "",
    ohne_abzug: Annotated[str, Form()] = "",
    auftrag: Annotated[str, Form()] = "",
):
    """„Gedruckt“ mit einem Klick: gelungenen Druck eintragen und das Filament von den passenden Spulen abziehen.

    Ist nicht eindeutig, welche Spulen das sind oder wie viel verbraucht wurde, wird erst nachgefragt.
    """
    model = _get_model(session, model_uuid, request)
    job = _parse_job(session, auftrag, request, model)
    day = _parse_date(printed_on)
    usages: dict[Spool, float] = {}
    spools = _print_spools(session, request)
    if spools and not ohne_abzug:
        needs = job_needs(job) if job else model_needs(model)
        assign_spools(needs, spools, job.printer_id if job else None)
        several_owners = len({s.created_by_id for s in spools}) > 1 and not _can_produce(request)
        if several_owners or _several_parts(model) or any(n.problem for n in needs):
            job_param = f"&auftrag={job.id}" if job else ""
            return RedirectResponse(f"/models/{model.uuid}/gedruckt?printed_on={day}{job_param}", status_code=303)
        for need in needs:
            usages[need.spool] = usages.get(need.spool, 0) + need.grams
    entry = Print(model=model, user_id=_viewer_id(request), printed_on=day, result="gut", filament=_print_filament(model, job))
    _set_usages(entry, list(usages.items()))
    session.add(entry)
    _finish_job(session, job, entry)
    if _can_edit(request, model):
        model.status = "gedruckt"
    session.commit()
    return RedirectResponse(_print_url(entry), status_code=303)


def _print_filament(model: Model, job: PrintJob | None) -> str:
    """Filament fürs Druckprotokoll: wie im Auftrag gewünscht, sonst wie bei der Vorlage eingetragen."""
    if job and job.filament_changes:
        return join_filaments(n.type for n in job_needs(job))
    return model.filaments


def _several_parts(model: Model) -> bool:
    """Bei Sammlungen ist offen, welche Teile gedruckt wurden, außer die Menge ist von Hand festgelegt."""
    return len(model.gram_files) > 1 and not model.grams_manual


@app.get("/models/{model_uuid}/gedruckt", response_class=HTMLResponse)
def ask_spools(model_uuid: str, request: Request, session: DbSession, printed_on: str = "", auftrag: str = ""):
    """Nachfrage, von welchen Spulen der Druck abgezogen werden soll."""
    model = _get_model(session, model_uuid, request)
    job = _parse_job(session, auftrag, request, model)
    spools = _print_spools(session, request)
    needs = job_needs(job) if job else model_needs(model)
    assign_spools(needs, spools, job.printer_id if job else None)
    return templates.TemplateResponse(
        request,
        "print_spools.html",
        {
            "model": model,
            "printed_on": _parse_date(printed_on).isoformat(),
            "job": job,
            "filament": _print_filament(model, job),
            "several_parts": _several_parts(model),
            "spools": spools,
            "usage_rows": [
                {
                    "ask": True, "spool_id": n.spool.id if n.spool else None, "color": n.color, "label": n.label,
                    "problem": n.problem, **({} if n.grams is None else {"grams": n.grams}),
                }
                for n in needs
            ],
        },
    )


@app.post("/models/{model_uuid}/status")
def set_status(model_uuid: str, request: Request, session: DbSession, status: Annotated[str, Form()] = ""):
    model = _get_editable_model(session, model_uuid, request)
    if status not in STATUSES:
        raise HTTPException(400, "Unbekannter Status")
    model.status = status
    session.commit()
    return RedirectResponse(f"/models/{model.uuid}", status_code=303)


@app.get("/drucke/{print_id}/bearbeiten", response_class=HTMLResponse)
def edit_print(print_id: int, request: Request, session: DbSession):
    entry = _get_editable_print(session, print_id, request)
    used = {u.spool_id for u in entry.usages}
    return templates.TemplateResponse(
        request,
        "print_edit.html",
        {
            "entry": entry,
            "model": entry.model,
            "printers": _printers(session),
            "spools": _print_spools(session, request, used),
            "usage_rows": [{"spool_id": u.spool_id, "grams": u.grams} for u in entry.usages if u.spool_id],
        },
    )


@app.post("/drucke/{print_id}/bearbeiten")
def update_print(
    print_id: int,
    request: Request,
    session: DbSession,
    sent: Annotated[set[str], Depends(_sent_fields)],
    printed_on: Annotated[str, Form()] = "",
    result: Annotated[str, Form()] = "gut",
    filament: Annotated[str, Form()] = "",
    note: Annotated[str, Form()] = "",
    remove_photo: Annotated[str, Form()] = "",
    usage_spool: Annotated[list[str], Form()] = [],  # noqa: B006
    usage_grams: Annotated[list[str], Form()] = [],  # noqa: B006
    printer_id: Annotated[str, Form()] = "",
    photo: UploadFile | None = None,
):
    entry = _get_editable_print(session, print_id, request)
    usages = _parse_usages(session, request, usage_spool, usage_grams, {u.spool_id for u in entry.usages})
    _fill_print(entry, printed_on, result, filament, note, photo)
    _set_usages(entry, usages)
    if "printer_id" in sent:
        entry.printer_id = _parse_printer(session, printer_id)
    if remove_photo and not (photo is not None and photo.filename):
        _delete_stored(entry.photo_path)
        entry.photo_path = ""
    session.commit()
    return RedirectResponse(_print_url(entry), status_code=303)


@app.post("/drucke/{print_id}/loeschen")
def delete_print(print_id: int, request: Request, session: DbSession):
    entry = _get_editable_print(session, print_id, request)
    model_uuid, photo_path = entry.model.uuid, entry.photo_path
    session.delete(entry)
    session.commit()
    _delete_stored(photo_path)
    return RedirectResponse(f"/models/{model_uuid}#drucke", status_code=303)


@app.get("/drucke/{print_id}/foto")
def print_photo(print_id: int, request: Request, session: DbSession):
    entry = _get_print(session, print_id, request)
    path = absolute_path(entry.photo_path) if entry.photo_path else None
    if path is None or not path.is_file():
        raise HTTPException(404, "Kein Foto")
    return FileResponse(path, content_disposition_type="inline")


@app.get("/models/{model_uuid}/preview")
def model_preview(model_uuid: str, session: DbSession, request: Request):
    """Vorschaubild: von Hand gewähltes Bild, sonst Foto aus den Dateien, sonst gespeichertes Vorschaubild."""
    return _preview_response(_get_model(session, model_uuid, request))


def _preview_response(model: Model) -> Response:
    model_id = model.id
    if model.cover.startswith("ansicht:") and snapshot_path(model_id).is_file():
        return FileResponse(snapshot_path(model_id), media_type="image/png")
    chosen = _cover_file(model)
    if chosen:
        file, name = chosen
        path = absolute_path(file.stored_path)
        if name:
            result = read_3mf_image(path, name)
            if result:
                return Response(result[0], media_type=result[1])
        elif path.is_file():
            return FileResponse(path, content_disposition_type="inline")
    image = _first_image(model)
    if image:
        return FileResponse(absolute_path(image.stored_path), content_disposition_type="inline")
    if has_thumbnail(model_id):
        return FileResponse(thumbnail_path(model_id), media_type="image/png")
    raise HTTPException(404, "Kein Vorschaubild")


@app.post("/api/models/{model_uuid}/thumbnail")
async def upload_thumbnail(model_uuid: str, request: Request, session: DbSession):
    model = _get_model(session, model_uuid, request)
    data = await request.body()
    if len(data) > MAX_THUMBNAIL_BYTES:
        raise HTTPException(413, "Bild zu groß")
    try:
        save_thumbnail(model.id, data)
    except ValueError:
        raise HTTPException(400, "Kein gültiges PNG") from None
    return Response(status_code=204)


class CoverBody(BaseModel):
    cover: str = ""  # leer = wieder automatisch


@app.post("/api/models/{model_uuid}/cover")
def api_set_cover(model_uuid: str, body: CoverBody, session: DbSession, request: Request):
    """Eines der vorhandenen Bilder als Vorschaubild festlegen."""
    model = _get_editable_model(session, model_uuid, request)
    if body.cover and body.cover not in _cover_choices(model):
        raise HTTPException(400, "Dieses Bild gehört nicht zum Modell")
    _set_cover(session, model, body.cover)
    return {"cover": model.cover}


def _cover_choices(model: Model) -> set[str]:
    choices = {f"file:{f.id}" for f in model.files if f.kind == "image" and not f.filename.lower().endswith(".svg")}
    for f in model.files:
        if f.filename.lower().endswith(".3mf"):
            choices |= {f"3mf:{f.id}:{img['name']}" for img in list_3mf_images(absolute_path(f.stored_path))}
    return choices


@app.post("/api/models/{model_uuid}/cover/ansicht")
async def api_cover_from_view(model_uuid: str, request: Request, session: DbSession):
    """Die im Browser gerenderte 3D-Ansicht (PNG) als Vorschaubild festlegen."""
    model = _get_editable_model(session, model_uuid, request)
    data = await request.body()
    if len(data) > MAX_THUMBNAIL_BYTES:
        raise HTTPException(413, "Bild zu groß")
    try:
        save_snapshot(model.id, data)
    except ValueError:
        raise HTTPException(400, "Kein gültiges PNG") from None
    # Der Zeitstempel ändert die Bildadresse, damit der Browser kein altes Bild zeigt
    _set_cover(session, model, f"ansicht:{time.time_ns()}")
    return {"cover": model.cover}


@app.get("/api/thumbnails/missing")
def missing_thumbnails(session: DbSession, request: Request):
    """Modelle ohne Vorschaubild. 3MF-Vorschaubilder werden dabei direkt ausgelesen."""
    thumbs = thumbnail_ids()
    result = []
    models = session.scalars(select(Model).where(_visible(request)).options(selectinload(Model.files))).all()
    for model in models:
        if _has_preview(model, thumbs):
            continue
        if _try_3mf_thumbnail(model):
            continue
        viewable = [
            {"id": f.id, "filename": f.filename, "size": f.size}
            for f in model.files
            if Path(f.filename).suffix.lower() in VIEWABLE
        ]
        if viewable:
            result.append({"id": model.uuid, "title": model.title, "files": viewable})
    return {"models": result}


@app.get("/thumbnails", response_class=HTMLResponse)
def thumbnails_page(request: Request):
    return templates.TemplateResponse(request, "thumbnails.html", {})


@app.get("/thumbnails/rest", response_class=HTMLResponse)
def thumbnails_rest(session: DbSession, request: Request):
    """Kacheln der Modelle, die (nach dem Erzeugen) noch kein Vorschaubild haben, als HTML-Ausschnitt."""
    thumbs = thumbnail_ids()
    models = session.scalars(select(Model).where(_visible(request)).options(selectinload(Model.files))).all()
    models = sorted((m for m in models if not _has_preview(m, thumbs)), key=_title_sort_key)
    renderable = {m.id for m in models if any(Path(f.filename).suffix.lower() in VIEWABLE for f in m.files)}
    return templates.TemplateResponse(
        request, "_ohne_vorschaubild.html", {"models": models, "renderable": renderable}
    )


@app.get("/models/{model_uuid}/zip")
def download_zip(model_uuid: str, session: DbSession, request: Request):
    """Alle Dateien eines Modells als ein ZIP."""
    model = _get_model(session, model_uuid, request)
    files = [(f.filename, absolute_path(f.stored_path)) for f in model.files]
    files = [(name, path) for name, path in files if path.is_file()]
    if not files:
        raise HTTPException(404, "Dateien fehlen im Speicher")
    name = safe_filename(model.title.replace("/", "-")).strip(". ") or "modell"
    disposition = f"attachment; filename*=UTF-8''{quote(name + '.zip', safe='')}"
    return StreamingResponse(
        stream_zip(files), media_type="application/zip", headers={"Content-Disposition": disposition}
    )


@app.get("/files/{file_id}/view")
def view_file(file_id: int, session: DbSession, request: Request):
    file = session.get(File, file_id)
    if file is None or not _can_see(request, file.model):
        raise HTTPException(404, "Datei nicht gefunden")
    path = absolute_path(file.stored_path)
    if not path.is_file():
        raise HTTPException(404, "Datei fehlt im Speicher")
    return FileResponse(path, content_disposition_type="inline")


@app.get("/files/{file_id}/bild")
def embedded_image(file_id: int, session: DbSession, request: Request, name: str = ""):
    """Ein in einer 3MF eingebettetes Bild (Druckplatte oder Foto)."""
    file = session.get(File, file_id)
    if file is None or not _can_see(request, file.model) or not file.filename.lower().endswith(".3mf"):
        raise HTTPException(404, "Datei nicht gefunden")
    result = read_3mf_image(absolute_path(file.stored_path), name)
    if result is None:
        raise HTTPException(404, "Bild nicht gefunden")
    data, media_type = result
    return Response(data, media_type=media_type, headers={"Cache-Control": "private, max-age=86400"})


@app.get("/files/{file_id}/download")
def download_file(file_id: int, session: DbSession, request: Request):
    file = session.get(File, file_id)
    if file is None or not _can_see(request, file.model):
        raise HTTPException(404, "Datei nicht gefunden")
    path = absolute_path(file.stored_path)
    if not path.is_file():
        raise HTTPException(404, "Datei fehlt im Speicher")
    return FileResponse(path, filename=file.filename)


@app.post("/api/files/{file_id}/link")
def create_file_link(file_id: int, session: DbSession, request: Request):
    """Kurzlebiger Download-Link ohne Anmeldung, damit Bambu Studio die 3MF selbst laden kann."""
    file = session.get(File, file_id)
    if file is None or not _can_see(request, file.model) or not file.filename.lower().endswith(".3mf"):
        raise HTTPException(404, "Datei nicht gefunden")
    expires, signature = make_file_link_token(file.id)
    # Bambu Studio nimmt den Dateinamen aus dem letzten Pfadteil.
    return {"url": f"/link/{file.id}/{expires}/{signature}/{quote(file.filename, safe='')}", "name": file.filename}


@app.get("/link/{file_id}/{expires}/{signature}/{name}")
def download_via_link(file_id: int, expires: int, signature: str, name: str, session: DbSession):
    if not check_file_link_token(file_id, expires, signature):
        raise HTTPException(404, "Link ungültig oder abgelaufen")
    file = session.get(File, file_id)
    if file is None or file.model.deleted_at is not None:
        raise HTTPException(404, "Datei nicht gefunden")
    path = absolute_path(file.stored_path)
    if not path.is_file():
        raise HTTPException(404, "Datei fehlt im Speicher")
    return FileResponse(path, filename=file.filename)


# --- Filamentlager ---------------------------------------------------------------


def _get_editable_spool(session: Session, spool_id: int, request: Request) -> Spool:
    spool = session.get(Spool, spool_id)
    if spool is None:
        raise HTTPException(404, "Spule nicht gefunden")
    if not _can_edit_spool(request, spool):
        raise HTTPException(403, "Nur der Producer, dem die Spule gehört, und Admins dürfen sie ändern")
    return spool


def _parse_price(raw: str) -> float | None:
    """Kilopreis in Euro; leer oder 0 = unbekannt."""
    try:
        value = float(raw.replace("€", "").strip().replace(",", ".") or 0)
    except ValueError:
        value = -1
    if not math.isfinite(value) or not 0 <= value <= 10_000:
        raise HTTPException(400, "Der Kilopreis muss eine Zahl in Euro sein")
    return value or None


def _fill_spool(
    spool: Spool, material: str, manufacturer: str, color_name: str, color: str, total: str, remaining: str, note: str,
    price_per_kg: str,
) -> None:
    material = join_filaments([material])
    if not material:
        raise HTTPException(400, "Bitte das Material angeben")
    if not re.fullmatch(r"#[0-9A-Fa-f]{6}", color):
        raise HTTPException(400, "Ungültige Farbe")
    total_grams = _parse_grams(total)
    # Ohne Angabe ist die Spule voll
    remaining_grams = _parse_grams(remaining) if remaining.strip() else total_grams
    spool.material = material
    spool.manufacturer = " ".join(manufacturer.split())[:100]
    spool.color_name = " ".join(color_name.split())[:100]
    spool.color = color.upper()
    spool.total_grams = total_grams
    # Nur bei echter Änderung neu ansetzen: das Formular zeigt den Rest gerundet
    if spool.id is None or remaining_grams != round(spool.remaining_grams, 1):
        spool.start_grams = remaining_grams + spool.used_grams
    spool.note = note.strip()
    spool.price_per_kg = _parse_price(price_per_kg)


@app.get("/filament", response_class=HTMLResponse)
def spools_page(
    request: Request,
    session: DbSession,
    vorlage: int | None = None,
    material: str = "",
    farbe: str = "",
    fast_leer: bool = False,
    producer: str = "",
):
    """Lager; mit ?vorlage=<ID> ist das Formular für eine neue Spule mit deren Werten vorausgefüllt."""
    spools = _spools(session)
    active = [s for s in spools if not s.empty]

    def matches(s: Spool, skip: str = "") -> bool:
        return (
            (skip == "material" or not material or s.material == material)
            and (skip == "farbe" or not farbe or s.color_group == farbe)
            and (skip == "fast_leer" or not fast_leer or s.almost_empty)
            and (skip == "producer" or not producer or str(s.created_by_id or 0) == producer)
        )

    # Jede Gruppe zählt mit den Filtern der anderen Gruppen, so lässt sich direkt umschalten
    materials = Counter(s.material for s in active if matches(s, skip="material"))
    colors = Counter(s.color_group for s in active if matches(s, skip="farbe"))
    owners = {"0": "Admins"} if any(s.created_by is None for s in active) else {}
    owners |= {str(u.id): label for u, label in distinct_labels(list({s.created_by for s in active if s.created_by}))}
    owner_counts = Counter(str(s.created_by_id or 0) for s in active if matches(s, skip="producer"))
    if material:
        materials.setdefault(material, 0)
    if farbe in COLOR_GROUPS:
        colors.setdefault(farbe, 0)
    return templates.TemplateResponse(
        request,
        "spools.html",
        {
            "active": [s for s in active if matches(s)],
            "total": len(active),
            "used_up": [s for s in spools if s.empty and matches(s)],
            "material": material,
            "color": farbe,
            "almost_empty": fast_leer,
            "producer": producer,
            "producer_facets": [
                (key, name, owner_counts[key]) for key, name in sorted(owners.items(), key=lambda o: o[1].lower())
            ],
            "owners": _possible_owners(session, request),
            "filtered": bool(material or farbe or fast_leer or producer),
            "material_facets": sorted(materials.items(), key=lambda f: f[0].lower()),
            "color_facets": [(name, dot, colors[name]) for name, dot in COLOR_GROUPS.items() if name in colors],
            "almost_empty_count": sum(s.almost_empty for s in active if matches(s, skip="fast_leer")),
            "manufacturers": sorted({s.manufacturer for s in spools if s.manufacturer}, key=str.lower),
            "spool": None,
            "source": next((s for s in spools if s.id == vorlage), None),
        },
    )


@app.post("/filament")
def add_spool(
    request: Request,
    session: DbSession,
    material: Annotated[str, Form()] = "",
    manufacturer: Annotated[str, Form()] = "",
    color_name: Annotated[str, Form()] = "",
    color: Annotated[str, Form()] = "#808080",
    total_grams: Annotated[str, Form()] = "1000",
    remaining_grams: Annotated[str, Form()] = "",
    price_per_kg: Annotated[str, Form()] = "",
    note: Annotated[str, Form()] = "",
    sealed: Annotated[str, Form()] = "",
    besitzer: Annotated[str, Form()] = "",
):
    _require_producer(request)
    spool = Spool(created_by_id=_viewer_id(request))
    _fill_spool(spool, material, manufacturer, color_name, color, total_grams, remaining_grams, note, price_per_kg)
    spool.sealed = bool(sealed)
    if besitzer and besitzer != str(spool.created_by_id):
        spool.created_by_id = _parse_owner(session, request, besitzer).id
    session.add(spool)
    session.commit()
    return RedirectResponse(f"/filament#spule-{spool.id}", status_code=303)


@app.get("/filament/{spool_id}/bearbeiten", response_class=HTMLResponse)
def edit_spool(spool_id: int, request: Request, session: DbSession):
    spool = _get_editable_spool(session, spool_id, request)
    return templates.TemplateResponse(
        request, "spool_edit.html",
        {"spool": spool, "manufacturers": [], "owners": _possible_owners(session, request)},
    )


@app.post("/filament/{spool_id}/bearbeiten")
def update_spool(
    spool_id: int,
    request: Request,
    session: DbSession,
    material: Annotated[str, Form()] = "",
    manufacturer: Annotated[str, Form()] = "",
    color_name: Annotated[str, Form()] = "",
    color: Annotated[str, Form()] = "#808080",
    total_grams: Annotated[str, Form()] = "1000",
    remaining_grams: Annotated[str, Form()] = "",
    price_per_kg: Annotated[str, Form()] = "",
    note: Annotated[str, Form()] = "",
    empty: Annotated[str, Form()] = "",
    sealed: Annotated[str, Form()] = "",
    besitzer: Annotated[str, Form()] = "",
):
    spool = _get_editable_spool(session, spool_id, request)
    _fill_spool(spool, material, manufacturer, color_name, color, total_grams, remaining_grams, note, price_per_kg)
    spool.empty = bool(empty)
    spool.sealed = bool(sealed) and not spool.empty
    if spool.empty or spool.sealed:
        spool.printer_id = None  # liegt dann nicht mehr im Filamentwechsler
    if besitzer and besitzer != str(spool.created_by_id):
        spool.created_by_id = _parse_owner(session, request, besitzer).id
        spool.printer_id = None  # der Drucker gehört noch dem bisherigen Besitzer
    session.commit()
    return RedirectResponse(f"/filament#spule-{spool.id}", status_code=303)


@app.post("/filament/{spool_id}/loeschen")
def delete_spool(spool_id: int, request: Request, session: DbSession):
    session.delete(_get_editable_spool(session, spool_id, request))
    session.commit()
    return RedirectResponse("/filament", status_code=303)


# --- Drucker und Druckaufträge ---


def _printers(session: Session) -> list[Printer]:
    return sorted(session.scalars(select(Printer)).all(), key=lambda p: (_norm(p.name), p.id))


def _get_printer(session: Session, printer_id: int) -> Printer:
    printer = session.get(Printer, printer_id)
    if printer is None:
        raise HTTPException(404, "Drucker nicht gefunden")
    return printer


def _get_editable_printer(session: Session, printer_id: int, request: Request) -> Printer:
    printer = _get_printer(session, printer_id)
    if not _can_edit_printer(request, printer):
        raise HTTPException(403, "Nur der Producer, dem der Drucker gehört, und Admins dürfen ihn ändern")
    return printer


def _parse_printer(session: Session, raw: str) -> int | None:
    """Drucker aus einem Formular; leer = keine Angabe."""
    if not raw:
        return None
    printer = session.get(Printer, int(raw)) if raw.isdecimal() else None
    if printer is None:
        raise HTTPException(400, "Diesen Drucker gibt es nicht mehr")
    return printer.id


def _fill_printer(printer: Printer, name: str, type_: str, note: str) -> None:
    printer.name = " ".join(name.split())[:100]
    if not printer.name:
        raise HTTPException(400, "Bitte einen Namen für den Drucker angeben")
    printer.type = " ".join(type_.split())[:100]
    printer.note = note.strip()


def _visible_jobs(request: Request, printer: Printer) -> list[PrintJob]:
    """Aufträge in Druckreihenfolge; fremde Aufträge und Modelle im Papierkorb fehlen."""
    return [j for j in printer.jobs if _can_see_job(request, j)]


def _new_jobs(session: Session, request: Request) -> list[PrintJob]:
    """Aufträge, die noch auf keinem Drucker eingeplant sind, älteste zuerst."""
    jobs = session.scalars(select(PrintJob).where(PrintJob.printer_id.is_(None)).order_by(PrintJob.position, PrintJob.id))
    return [j for j in jobs if _can_see_job(request, j)]


def _bound_producer(model: Model) -> User | None:
    """Vorlagen, die ein Producer hochgeladen hat, druckt nur er; alle anderen (auch von Admins) jeder Producer."""
    return model.created_by if model.created_by is not None and model.created_by.is_producer else None


def _producers(session: Session, request: Request, model: Model | None = None) -> list[User]:
    """Wem der Benutzer einen Druckauftrag geben kann.

    Das sind alle Producer, Admins mit eigenem Drucker und man selbst, wenn man drucken darf; gibt es niemanden,
    die Admins. Private Modelle sieht kein anderer, dafür kommt nur man selbst infrage,
    und für Vorlagen eines Producers nur dieser.
    """
    viewer = _viewer_id(request) if _can_produce(request) else None
    owners = set(session.scalars(select(Printer.created_by_id)))
    users = users_by_name(session)
    result = [u for u in users if u.is_producer or (u.is_admin and u.id in owners) or u.id == viewer]
    result = result or [u for u in users if u.is_admin]
    if model is not None and model.is_private:
        result = [u for u in result if u.id == _viewer_id(request)]
    if model is not None and (bound := _bound_producer(model)):
        result = [u for u in result if u.id == bound.id]
    return sorted(result, key=lambda u: user_key(u.producer_label))


def _parse_producer(session: Session, request: Request, raw: str, models: list[Model]) -> int | None:
    """Gewählter Producer; ohne Angabe der einzige, der infrage kommt."""
    if not request.state.auth_active:
        return None
    allowed = [u.id for u in _producers(session, request)]
    if not raw:
        possible = {bound.id for m in models if (bound := _bound_producer(m))} or set(allowed)
        if len(possible) == 1:
            raw = str(possible.pop())
    if not raw.isdecimal() or int(raw) not in allowed:
        raise HTTPException(400, "Bitte einen Producer wählen")
    if any(m.is_private for m in models) and int(raw) != _viewer_id(request):
        raise HTTPException(403, "Private Modelle sieht der Producer nicht. Bitte erst für alle sichtbar machen.")
    for model in models:
        bound = _bound_producer(model)
        if bound is not None and bound.id != int(raw):
            raise HTTPException(
                400, f"„{model.title}“ hat {bound.producer_label} hochgeladen und kann nur dort beauftragt werden."
            )
    return int(raw)


def _add_job(
    session: Session, request: Request, model: Model, producer_id: int | None, note: str = "",
    changes: list[Change] | None = None,
) -> PrintJob:
    """Auftrag an einen Producer schicken."""
    job = PrintJob(
        model=model, user_id=_viewer_id(request), producer_id=producer_id, note=note.strip(),
        position=_next_position(session, None), filament_changes=dump_changes(changes or []),
    )
    session.add(job)
    return job


def _next_position(session: Session, printer_id: int | None) -> int:
    last = session.scalar(select(func.max(PrintJob.position)).where(PrintJob.printer_id == printer_id))
    return (last or 0) + 1


def _job_rows(needs: list[Need], changes: list[Change] = []) -> list[dict]:  # noqa: B006
    """Zeilen im Auftragsformular: je Filament der Vorlage eine, mit der bisher gewünschten Abweichung."""
    return [
        {
            "from": f"{n.type}|{n.color}" if n else f"{c.from_type}|{c.from_color}",
            "label": n.label if n else c.from_label,
            "type": n.type if n else c.from_type,
            "color": n.color if n else c.from_color,
            "grams": n.grams if n else None,
            "change": c,
        }
        for n, c in pair_changes(needs, changes)
    ]


# Auswahl je Filament im Auftragsformular; sonst steht dort die ID einer Spule
LIKE_MODEL, KEEP_CHANGE, OTHER_FILAMENT = "vorlage", "bisher", "anders"


def _filament_choices(
    filament_von: Annotated[list[str], Form()] = [],  # noqa: B006
    filament_wahl: Annotated[list[str], Form()] = [],  # noqa: B006
    filament_material: Annotated[list[str], Form()] = [],  # noqa: B006
    filament_farbe: Annotated[list[str], Form()] = [],  # noqa: B006
) -> list[tuple[str, str, str, str]]:
    """Filamentzeilen eines Auftragsformulars: Filament der Vorlage, Auswahl, eigenes Material, eigene Farbe."""
    if not len(filament_von) == len(filament_wahl) == len(filament_material) == len(filament_farbe):
        raise HTTPException(400, "Unvollständige Angaben zum Filament")
    return list(zip(filament_von, filament_wahl, filament_material, filament_farbe))


FilamentChoices = Annotated[list[tuple[str, str, str, str]], Depends(_filament_choices)]


def _parse_changes(
    session: Session, choices: list[tuple[str, str, str, str]], producer_id: int | None, rows: list[dict]
) -> list[Change]:
    """Gewünschte Abweichungen aus dem Formular; rows: bisherige Zeilen, um unveränderte zu übernehmen."""
    producer = session.get(User, producer_id) if producer_id else None
    current = {row["from"]: row["change"] for row in rows}
    changes = []
    for source, choice, material, color in choices:
        from_type, _, from_color = source.partition("|")
        if from_color and not re.fullmatch(r"#[0-9A-F]{6}", from_color):
            raise HTTPException(400, "Ungültige Farbe")
        if choice == LIKE_MODEL:
            continue
        if choice == KEEP_CHANGE:
            if current.get(source):
                changes.append(current[source])
            continue
        if choice == OTHER_FILAMENT:
            if color and color not in COLOR_GROUPS:
                raise HTTPException(400, "Unbekannte Farbe")
            change = Change(from_type, from_color, join_filaments([material]) or from_type, COLOR_GROUPS.get(color, ""))
        else:
            spool = session.get(Spool, int(choice)) if choice.isdecimal() else None
            if spool is None:
                raise HTTPException(400, "Diese Spule gibt es nicht mehr")
            if not _belongs_to(spool, producer):
                raise HTTPException(400, "Diese Spule gehört einem anderen Producer")
            change = Change(from_type, from_color, spool.material, spool.color, spool.color_name)
        if (change.type, change.color) != (from_type, from_color):
            changes.append(change)
    return changes


def _get_editable_job(session: Session, job_id: int, request: Request) -> PrintJob:
    job = session.get(PrintJob, job_id)
    if job is None or not _can_see_job(request, job):
        raise HTTPException(404, "Diesen Druckauftrag gibt es nicht mehr")
    if not _can_edit_job(request, job):
        raise HTTPException(403, "Der Auftrag ist schon eingeplant, ändern kann ihn nur noch der Producer")
    return job


def _get_managed_job(session: Session, job_id: int, request: Request) -> PrintJob:
    job = _get_editable_job(session, job_id, request)
    if not _can_manage_job(request, job):
        raise HTTPException(403, "Das darf nur der Producer, dem der Auftrag zugewiesen ist")
    return job


def _parse_job(session: Session, raw: str, request: Request, model: Model) -> PrintJob | None:
    """Der Auftrag, den ein Druck erledigt; leer = Druck ohne Auftrag."""
    if not raw:
        return None
    job = _get_managed_job(session, int(raw) if raw.isdecimal() else 0, request)
    if job.model_id != model.id:
        raise HTTPException(400, "Der Druckauftrag gehört zu einem anderen Modell")
    return job


def _finish_job(session: Session, job: PrintJob | None, entry: Print) -> None:
    """Drucker ins Protokoll übernehmen; nach einem Fehldruck bleibt der Auftrag offen."""
    if job is None:
        return
    entry.printer_id = job.printer_id or entry.printer_id
    if entry.result != "fehl":
        session.delete(job)


def _only_job(request: Request, model: Model) -> PrintJob | None:
    """Der einzige offene Auftrag des Modells, falls ihn der Benutzer erledigen darf."""
    jobs = [j for j in model.jobs if _can_manage_job(request, j)]
    return jobs[0] if len(jobs) == 1 else None


@app.get("/drucker", response_class=HTMLResponse)
def printers_page(request: Request, session: DbSession):
    printers = _printers(session)
    new_jobs = _new_jobs(session, request)
    queues = {p.id: _visible_jobs(request, p) for p in printers}
    jobs = [*new_jobs, *(j for queue in queues.values() for j in queue)]
    models = {j.model for j in jobs}
    possible = {m.id: _producers(session, request, m) for m in {j.model for j in new_jobs}}
    # Der bisherige Producer bleibt wählbar, sonst wechselt ihn das Formular beim Speichern unbemerkt
    producers = {
        j.id: possible[j.model_id] + ([j.producer] if j.producer and j.producer not in possible[j.model_id] else [])
        for j in new_jobs
    }
    spools = _usable(_spools(session))
    return templates.TemplateResponse(
        request,
        "printers.html",
        {
            "printers": printers,
            "new_jobs": new_jobs,
            "own_printers": [p for p in printers if _owns(request, p.created_by_id)],
            "producers": producers,
            "stock": {
                j.id: _stock(spools, producers[j.id] if j.printer_id is None else [j.producer] if j.producer else [])
                for j in jobs
            },
            "queues": queues,
            "job_rows": {j.id: _job_rows(model_needs(j.model), job_changes(j)) for j in jobs},
            "previews": {m.id for m in models if _has_preview(m)},
            "primary_3mf": {m.id: _primary_3mf(m) for m in models},
            "spools": spools,
            # Ohne zugeordnete Spulen gibt es nichts zu vergleichen
            "missing": {
                j.id: missing_in_changer(job_needs(j), p.spools) for p in printers if p.spools for j in queues[p.id]
            },
            "printer": None,
            "today": date.today().isoformat(),
        },
    )


@app.post("/drucker")
def add_printer(
    request: Request,
    session: DbSession,
    name: Annotated[str, Form()] = "",
    type: Annotated[str, Form()] = "",
    note: Annotated[str, Form()] = "",
):
    _require_producer(request)
    printer = Printer(created_by_id=_viewer_id(request))
    _fill_printer(printer, name, type, note)
    session.add(printer)
    session.commit()
    return RedirectResponse(f"/drucker#drucker-{printer.id}", status_code=303)


def _possible_owners(session: Session, request: Request) -> list[User]:
    """An wen Drucker und Spulen übergeben werden können; das machen nur Admins."""
    if request.state.user is None or not request.state.user.is_admin:
        return []
    return users_by_name(session, or_(User.is_producer, User.is_admin))


def _parse_owner(session: Session, request: Request, raw: str) -> User:
    owner = next((u for u in _possible_owners(session, request) if str(u.id) == raw), None)
    if owner is None:
        raise HTTPException(400, "Übergeben können nur Admins, und nur an Producer und Admins")
    return owner


@app.get("/drucker/{printer_id}/bearbeiten", response_class=HTMLResponse)
def edit_printer(printer_id: int, request: Request, session: DbSession):
    printer = _get_editable_printer(session, printer_id, request)
    return templates.TemplateResponse(request, "printer_edit.html", {"printer": printer, "owners": _possible_owners(session, request)})


@app.post("/drucker/{printer_id}/bearbeiten")
def update_printer(
    printer_id: int,
    request: Request,
    session: DbSession,
    name: Annotated[str, Form()] = "",
    type: Annotated[str, Form()] = "",
    note: Annotated[str, Form()] = "",
    besitzer: Annotated[str, Form()] = "",
):
    printer = _get_editable_printer(session, printer_id, request)
    _fill_printer(printer, name, type, note)
    if besitzer and besitzer != str(printer.created_by_id):
        owner = _parse_owner(session, request, besitzer)
        printer.created_by_id = owner.id
        for job in printer.jobs:
            job.producer_id = owner.id  # was darauf eingeplant ist, geht mit
        for spool in printer.spools:
            spool.created_by_id = owner.id
    session.commit()
    return RedirectResponse(f"/drucker#drucker-{printer.id}", status_code=303)


@app.post("/drucker/{printer_id}/loeschen")
def delete_printer(printer_id: int, request: Request, session: DbSession):
    """Drucker löschen; seine offenen Aufträge sind danach wieder neu und lassen sich anders einplanen."""
    printer = _get_editable_printer(session, printer_id, request)
    position = _next_position(session, None)
    for job in list(printer.jobs):
        job.printer = None
        job.position = position
        position += 1
    session.flush()
    session.delete(printer)
    session.commit()
    return RedirectResponse("/drucker", status_code=303)


@app.post("/drucker/{printer_id}/spulen")
def load_spool(printer_id: int, request: Request, session: DbSession, spool_id: Annotated[int, Form()]):
    """Spule in den Filamentwechsler legen; aus einem anderen Drucker wird sie dabei herausgenommen."""
    printer = _get_editable_printer(session, printer_id, request)
    spool = session.get(Spool, spool_id)
    if spool is None or spool.empty:
        raise HTTPException(400, "Diese Spule gibt es nicht mehr oder sie ist leer")
    if not _belongs_to(spool, printer.created_by):
        raise HTTPException(400, "Die Spule gehört einem anderen Producer als der Drucker")
    if spool.created_by_id is None:
        spool.created_by_id = printer.created_by_id
    spool.printer = printer
    spool.sealed = False
    session.commit()
    return RedirectResponse(f"/drucker#drucker-{printer.id}", status_code=303)


@app.post("/drucker/{printer_id}/spulen/{spool_id}/entfernen")
def unload_spool(printer_id: int, spool_id: int, request: Request, session: DbSession):
    printer = _get_editable_printer(session, printer_id, request)
    spool = session.get(Spool, spool_id)
    if spool is not None and spool.printer_id == printer.id:
        spool.printer = None
        session.commit()
    return RedirectResponse(f"/drucker#drucker-{printer.id}", status_code=303)


@app.post("/models/{model_uuid}/auftraege")
def add_job(
    model_uuid: str,
    request: Request,
    session: DbSession,
    filament: FilamentChoices,
    producer_id: Annotated[str, Form()] = "",
    note: Annotated[str, Form()] = "",
):
    """Druck bei einem Producer beauftragen: darf jeder, der das Modell sieht."""
    model = _get_model(session, model_uuid, request)
    producer = _parse_producer(session, request, producer_id, [model])
    _add_job(session, request, model, producer, note, _parse_changes(session, filament, producer, []))
    session.commit()
    return RedirectResponse(f"/models/{model.uuid}#auftraege", status_code=303)


class JobsBody(BaseModel):
    ids: list[str]  # UUIDs der Modelle
    producer_id: int | None = None


@app.post("/api/auftraege")
def api_add_jobs(body: JobsBody, session: DbSession, request: Request):
    """Mehrere Vorlagen auf einmal beauftragen, in der Reihenfolge der Auswahl."""
    models = {m.uuid: m for m in session.scalars(select(Model).where(Model.uuid.in_(body.ids), _visible(request))).all()}
    chosen = [models[i] for i in dict.fromkeys(body.ids) if i in models]
    producer = _parse_producer(session, request, str(body.producer_id or ""), chosen)
    for model in chosen:
        _add_job(session, request, model, producer)
    session.commit()
    return {"added": len(chosen)}


@app.post("/auftraege/{job_id}/bearbeiten")
def update_job(
    job_id: int,
    request: Request,
    session: DbSession,
    sent: Annotated[set[str], Depends(_sent_fields)],
    filament: FilamentChoices,
    printer_id: Annotated[str, Form()] = "",
    producer_id: Annotated[str, Form()] = "",
    note: Annotated[str, Form()] = "",
):
    """Auftrag ändern, einem anderen Producer geben oder auf einem Drucker einplanen (leer = wieder neu); nicht mitgeschickte Felder bleiben."""
    job = _get_editable_job(session, job_id, request)
    if "printer_id" in sent:
        _get_managed_job(session, job_id, request)
        target = _parse_printer(session, printer_id)
        if target != job.printer_id:
            if target and not _owns(request, _get_printer(session, target).created_by_id):
                raise HTTPException(403, "Einplanen geht nur auf den eigenen Druckern")
            job.position = _next_position(session, target)
            job.printer_id = target
    if "producer_id" in sent and producer_id != str(job.producer_id or ""):
        if job.printer_id is not None:
            raise HTTPException(400, "Der Auftrag ist schon auf einem Drucker eingeplant")
        job.producer_id = _parse_producer(session, request, producer_id, [job.model])
    if "note" in sent:
        job.note = note.strip()
    if "filament_wahl" in sent:
        rows = _job_rows(model_needs(job.model), job_changes(job))
        job.filament_changes = dump_changes(_parse_changes(session, filament, job.producer_id, rows))
    session.commit()
    return RedirectResponse(f"/drucker#auftrag-{job.id}", status_code=303)


@app.post("/auftraege/{job_id}/verschieben")
def move_job(job_id: int, request: Request, session: DbSession, richtung: Annotated[str, Form()] = ""):
    """Einen Platz nach vorn („hoch“) oder nach hinten („runter“)."""
    job = _get_managed_job(session, job_id, request)
    if richtung not in ("hoch", "runter"):
        raise HTTPException(400, "Unbekannte Richtung")
    if job.printer is None:
        raise HTTPException(400, "Der Auftrag ist noch auf keinem Drucker eingeplant")
    jobs = _visible_jobs(request, job.printer)
    index = jobs.index(job) + (-1 if richtung == "hoch" else 1)
    if 0 <= index < len(jobs):
        other = jobs[index]
        job.position, other.position = other.position, job.position
        session.commit()
    return RedirectResponse(f"/drucker#auftrag-{job.id}", status_code=303)


@app.post("/auftraege/{job_id}/loeschen")
def delete_job(job_id: int, request: Request, session: DbSession, zurueck: Annotated[str, Form()] = ""):
    job = _get_editable_job(session, job_id, request)
    target = f"/drucker#drucker-{job.printer_id}" if job.printer_id else "/drucker"
    if zurueck == "modell":
        target = f"/models/{job.model.uuid}#auftraege"
    session.delete(job)
    session.commit()
    return RedirectResponse(target, status_code=303)


# --- Anmeldung und Benutzerverwaltung ---


def _safe_next(target: str) -> str:
    """Nur Pfade dieser Seite als Rücksprungziel zulassen."""
    if target.startswith("/") and not target.startswith("//") and "\\" not in target:
        return target
    return "/"


def _is_https(request: Request) -> bool:
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "") == "https"


def _login_response(request: Request, user: User, target: str) -> Response:
    response = RedirectResponse(target, status_code=303)
    response.set_cookie(
        COOKIE_NAME,
        make_session_cookie(user),
        max_age=SESSION_SECONDS,
        httponly=True,
        samesite="lax",
        secure=_is_https(request),
    )
    return response


def _current_user(request: Request) -> User:
    user = request.state.user
    if user is None:
        raise HTTPException(404)
    return user


def _require_admin(request: Request) -> None:
    """Admins dürfen Benutzer verwalten und Ordner importieren. Solange es keine Benutzer gibt, darf jeder den ersten anlegen."""
    if not request.state.auth_active:
        return
    user = request.state.user
    if user is None or not user.is_admin:
        raise HTTPException(403, "Nur für Admins")


def _update_hint() -> str:
    """Kurztext für den Menüpunkt „Update“, leer solange nichts Neues bekannt ist."""
    found = updates.state().update
    if found is None or not found.available:
        return ""
    return f"Version {found.version} ist verfügbar" if found.version else "Auf GitHub gibt es einen neueren Stand"


templates.env.globals["update_hint"] = _update_hint


@app.get("/update", response_class=HTMLResponse)
def update_page(request: Request):
    _require_admin(request)
    return templates.TemplateResponse(
        request,
        "update.html",
        {
            "state": updates.state(),
            "commit": updates.COMMIT,
            "repo_url": updates.REPO_URL,
            "command": updates.UPDATE_COMMAND,
            "auto_check": updates.auto_check(),
            "channel": updates.channel(),
            "can_install": request.state.auth_active and updates.can_install(),
            "run": updates.last_run(),
        },
    )


@app.post("/update/starten")
def start_update(request: Request):
    """Update auf dem Server anstoßen. Nie ohne Anmeldung, auch wenn es noch keine Benutzer gibt."""
    _require_admin(request)
    if not request.state.auth_active:
        raise HTTPException(403, "Nur für Admins")
    if not updates.can_install():
        raise HTTPException(409, "Der Update-Dienst ist auf dem Server nicht eingerichtet")
    if not updates.last_run().active:
        updates.request_install()
    return RedirectResponse("/update", status_code=303)


@app.get("/api/update")
def update_run(request: Request):
    _require_admin(request)
    run = updates.last_run()
    return {"active": run.active, "log": run.log}


@app.post("/update")
def check_for_update(request: Request, kanal: Annotated[str, Form()] = ""):
    """Jetzt prüfen und dabei, wenn angegeben, den Weg wechseln (main oder letzte Version)."""
    _require_admin(request)
    if kanal:
        if kanal not in updates.CHANNELS:
            raise HTTPException(400, "Unbekannte Auswahl")
        updates.set_channel(kanal)
    updates.check()
    return RedirectResponse("/update", status_code=303)


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, next: str = "/"):
    if request.state.user is not None or not request.state.auth_active:
        return RedirectResponse(_safe_next(next), status_code=303)
    return templates.TemplateResponse(request, "login.html", {"next": _safe_next(next), "error": None, "username": ""})


@app.post("/login", response_class=HTMLResponse)
def login(
    request: Request,
    session: DbSession,
    username: Annotated[str, Form()] = "",
    password: Annotated[str, Form()] = "",
    next: Annotated[str, Form()] = "/",
):
    user = find_user(session, username)
    if user is None or not verify_password(password, user.password_hash):
        return templates.TemplateResponse(
            request,
            "login.html",
            {"next": _safe_next(next), "error": "Anmeldename oder Passwort stimmt nicht.", "username": username},
            status_code=401,
        )
    return _login_response(request, user, _safe_next(next))


@app.post("/logout")
def logout():
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(COOKIE_NAME)
    return response


@app.get("/konto", response_class=HTMLResponse)
def account_page(request: Request, msg: str = "", hinweis: str = ""):
    user = _current_user(request)
    context = {"account": user, "error": None, "msg": msg, "hint": hinweis}
    return templates.TemplateResponse(request, "account.html", context)


def _saved(page: str, msg: str, hint: str = "") -> RedirectResponse:
    url = f"{page}?msg={quote(msg)}" + (f"&hinweis={quote(hint)}" if hint else "")
    return RedirectResponse(url, status_code=303)


@app.post("/konto/namen", response_class=HTMLResponse)
def change_own_names(
    request: Request,
    session: DbSession,
    display_name: Annotated[str, Form()] = "",
    producer_name: Annotated[str | None, Form()] = None,
):
    user = session.get(User, _current_user(request).id)
    error = validate_names(display_name, producer_name or "")
    if error:
        return templates.TemplateResponse(
            request, "account.html", {"account": user, "error": error, "msg": ""}, status_code=400
        )
    set_names(user, display_name, producer_name)
    session.commit()
    return _saved("/konto", "Gespeichert.", producer_name_hint(session, user))


def _set_avatar(session: Session, user: User, token: str) -> None:
    old, user.avatar = user.avatar, token
    session.commit()
    delete_avatar(old)


@app.post("/konto/bild", response_class=HTMLResponse)
def change_own_avatar(request: Request, session: DbSession, bild: UploadFile):
    user = session.get(User, _current_user(request).id)
    try:
        token = save_avatar(bild.file.read(MAX_AVATAR_BYTES + 1))
    except ValueError:
        error = "Das Profilbild konnte nicht gespeichert werden. Bitte ein anderes Bild wählen."
        return templates.TemplateResponse(
            request, "account.html", {"account": user, "error": error, "msg": ""}, status_code=400
        )
    _set_avatar(session, user, token)
    return _saved("/konto", "Profilbild gespeichert.")


@app.post("/konto/bild/entfernen")
def remove_own_avatar(request: Request, session: DbSession):
    _set_avatar(session, session.get(User, _current_user(request).id), "")
    return _saved("/konto", "Profilbild entfernt.")


@app.get("/benutzer/{user_id}/bild")
def user_avatar(user_id: int, session: DbSession):
    """Profilbild, für alle Angemeldeten. Die Seiten hängen die Kennung an, daher darf der Browser es behalten."""
    user = _get_user(session, user_id)
    if not user.avatar or not avatar_path(user.avatar).is_file():
        raise HTTPException(404, "Kein Profilbild")
    headers = {"Cache-Control": "private, max-age=604800", "X-Content-Type-Options": "nosniff"}
    return FileResponse(avatar_path(user.avatar), media_type="image/jpeg", headers=headers)


@app.post("/benutzer/{user_id}/bild/entfernen")
def remove_user_avatar(request: Request, user_id: int, session: DbSession):
    _require_admin(request)
    user = _get_user(session, user_id)
    _set_avatar(session, user, "")
    return _saved("/benutzer", f"Profilbild von „{user.username}“ entfernt.")


@app.post("/konto/anzeige")
def change_own_view(request: Request, session: DbSession, show_private: Annotated[str, Form()] = ""):
    user = session.get(User, _current_user(request).id)
    user.show_private = bool(show_private)
    session.commit()
    state = "angezeigt" if user.show_private else "ausgeblendet"
    return _saved("/konto", f"Gespeichert. Private Vorlagen werden in der Übersicht {state}.")


@app.post("/konto/passwort", response_class=HTMLResponse)
def change_own_password(
    request: Request,
    session: DbSession,
    current: Annotated[str, Form()] = "",
    new: Annotated[str, Form()] = "",
    repeat: Annotated[str, Form()] = "",
):
    user = session.get(User, _current_user(request).id)
    error = None
    if not verify_password(current, user.password_hash):
        error = "Das bisherige Passwort stimmt nicht."
    elif new != repeat:
        error = "Die beiden neuen Passwörter stimmen nicht überein."
    else:
        error = validate_password(new)
    if error:
        return templates.TemplateResponse(
            request, "account.html", {"account": user, "error": error, "msg": ""}, status_code=400
        )
    user.password_hash = hash_password(new)
    session.commit()
    # Neues Cookie ausstellen, da das alte mit dem Passwortwechsel ungültig wird
    return _login_response(request, user, "/konto?msg=" + quote("Passwort geändert."))


def _users_page(
    request: Request, session: Session, error: str | None = None, msg: str = "", hint: str = "", form=None, status=200
):
    users = users_by_name(session)
    return templates.TemplateResponse(
        request,
        "users.html",
        {"users": users, "error": error, "msg": msg, "hint": hint, "form": form or {}, "first_user": not users,
         "roles": ROLES},
        status_code=status,
    )


@app.get("/benutzer", response_class=HTMLResponse)
def users_page(request: Request, session: DbSession, msg: str = "", hinweis: str = ""):
    _require_admin(request)
    return _users_page(request, session, msg=msg, hint=hinweis)


@app.post("/benutzer", response_class=HTMLResponse)
def add_user(
    request: Request,
    session: DbSession,
    username: Annotated[str, Form()] = "",
    display_name: Annotated[str, Form()] = "",
    producer_name: Annotated[str, Form()] = "",
    password: Annotated[str, Form()] = "",
    rolle: Annotated[str, Form()] = "benutzer",
):
    _require_admin(request)
    first_user = user_count(session) == 0
    _check_role(rolle)
    error = validate_new_user(session, username, password) or validate_names(display_name, producer_name)
    if error:
        form = {"username": username, "display_name": display_name, "producer_name": producer_name, "role": rolle}
        return _users_page(request, session, error=error, form=form, status=400)
    user = create_user(session, username, password, "admin" if first_user else rolle, display_name, producer_name)
    if first_user:
        # Wer den ersten Benutzer anlegt, wird gleich damit angemeldet
        return _login_response(request, user, "/benutzer?msg=" + quote(f"Admin „{user.username}“ angelegt."))
    return _saved("/benutzer", f"Benutzer „{user.username}“ angelegt.", producer_name_hint(session, user))


def _check_role(role: str) -> None:
    if role not in ROLES:
        raise HTTPException(400, "Unbekannte Rolle")


def _get_user(session: Session, user_id: int) -> User:
    user = session.get(User, user_id)
    if user is None:
        raise HTTPException(404, "Benutzer nicht gefunden")
    return user


@app.post("/benutzer/{user_id}/namen", response_class=HTMLResponse)
def set_user_names(
    request: Request,
    user_id: int,
    session: DbSession,
    display_name: Annotated[str, Form()] = "",
    producer_name: Annotated[str | None, Form()] = None,
):
    _require_admin(request)
    user = _get_user(session, user_id)
    error = validate_names(display_name, producer_name or "")
    if error:
        return _users_page(request, session, error=f"{user.username}: {error}", status=400)
    set_names(user, display_name, producer_name)
    session.commit()
    return _saved("/benutzer", f"Namen für „{user.username}“ gespeichert.", producer_name_hint(session, user))


@app.post("/benutzer/{user_id}/passwort", response_class=HTMLResponse)
def set_user_password(request: Request, user_id: int, session: DbSession, password: Annotated[str, Form()] = ""):
    _require_admin(request)
    user = _get_user(session, user_id)
    error = validate_password(password)
    if error:
        return _users_page(request, session, error=f"{user.username}: {error}", status=400)
    user.password_hash = hash_password(password)
    session.commit()
    if request.state.user is not None and request.state.user.id == user.id:
        return _login_response(request, user, "/benutzer?msg=" + quote("Dein Passwort wurde geändert."))
    return RedirectResponse("/benutzer?msg=" + quote(f"Passwort für „{user.username}“ geändert."), status_code=303)


def _hand_over(session: Session, user: User, admin_id: int | None) -> None:
    """Drucker, Spulen und zugewiesene Aufträge gehen an den Admin, wenn ein Producer wegfällt."""
    for spool in session.scalars(select(Spool).where(Spool.created_by_id == user.id)).all():
        spool.created_by_id = admin_id
    for printer in session.scalars(select(Printer).where(Printer.created_by_id == user.id)).all():
        printer.created_by_id = admin_id
    for job in session.scalars(select(PrintJob).where(PrintJob.producer_id == user.id)).all():
        job.producer_id = admin_id
        if job.model.private_owner_id == user.id:
            job.printer = None  # sieht der Admin nicht; so kann der Besitzer den Auftrag noch zurückziehen


@app.post("/benutzer/{user_id}/rolle", response_class=HTMLResponse)
def change_role(request: Request, user_id: int, session: DbSession, rolle: Annotated[str, Form()] = ""):
    _require_admin(request)
    user = _get_user(session, user_id)
    _check_role(rolle)
    if request.state.user is not None and request.state.user.id == user.id:
        return _users_page(request, session, error="Du kannst deine eigene Rolle nicht ändern.", status=400)
    if user.is_admin and rolle != "admin" and admin_count(session) <= 1:
        return _users_page(request, session, error="Es muss mindestens einen Admin geben.", status=400)
    set_role(user, rolle)
    if rolle == "benutzer":
        _hand_over(session, user, _viewer_id(request))
    session.commit()
    return RedirectResponse("/benutzer?msg=" + quote(f"„{user.username}“ ist jetzt {user.role_label}."), status_code=303)


@app.post("/benutzer/{user_id}/delete", response_class=HTMLResponse)
def delete_user(request: Request, user_id: int, session: DbSession):
    _require_admin(request)
    user = _get_user(session, user_id)
    if request.state.user is not None and request.state.user.id == user.id:
        return _users_page(request, session, error="Du kannst dich nicht selbst löschen.", status=400)
    if user.is_admin and admin_count(session) <= 1:
        return _users_page(request, session, error="Es muss mindestens einen Admin geben.", status=400)
    name, avatar = user.username, user.avatar
    # Private Modelle gehen an den löschenden Admin über und bleiben privat
    private = session.scalars(select(Model).where(Model.private_owner_id == user.id)).all()
    for model in private:
        model.private_owner_id = request.state.user.id if request.state.user is not None else None
    # Seine übrigen Modelle dürfen danach nur noch Admins ändern
    for model in session.scalars(select(Model).where(Model.created_by_id == user.id)).all():
        model.created_by_id = None
    for entry in session.scalars(select(Print).where(Print.user_id == user.id)).all():
        entry.user_id = None
    _hand_over(session, user, _viewer_id(request))
    for job in session.scalars(select(PrintJob).where(PrintJob.user_id == user.id)).all():
        job.user_id = None
    session.execute(delete(Favorite).where(Favorite.user_id == user.id))
    session.delete(user)
    session.commit()
    delete_avatar(avatar)
    msg = f"Benutzer „{name}“ gelöscht."
    if private:
        msg += " 1 privates Modell gehört" if len(private) == 1 else f" {len(private)} private Modelle gehören"
        msg += " jetzt dir."
    return RedirectResponse("/benutzer?msg=" + quote(msg), status_code=303)
