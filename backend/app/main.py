from contextlib import asynccontextmanager
import logging
import os
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.database import Base, SessionLocal, engine, ensure_schema_migrations
from app.routers.analytics import router as analytics_router
from app.routers.auth import router as auth_router
from app.routers.collections import router as collections_router
from app.routers.exams import router as exams_router
from app.routers.history import router as history_router
from app.routers.reports import router as reports_router
from app.seed import seed_initial_data

FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize database tables, apply safe schema migrations, and seed default exams."""
    Base.metadata.create_all(bind=engine)
    ensure_schema_migrations(engine)
    db = SessionLocal()
    try:
        seed_initial_data(db)
    finally:
        db.close()
    yield


app = FastAPI(
    title="QuizPrep MVP API",
    description=(
        "Backend API cho nền tảng ôn thi trắc nghiệm trực tuyến QuizPrep MVP "
        "(FastAPI + SQLAlchemy + SQLite/PostgreSQL)."
    ),
    version="1.2.0",
    lifespan=lifespan,
)

raw_origins = os.getenv("CORS_ORIGINS", "*")
allow_origins = [o.strip() for o in raw_origins.split(",") if o.strip()] or ["*"]

app.add_middleware(
    CORSMiddleware,
    allow_origins=allow_origins,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(analytics_router)
app.include_router(auth_router)
app.include_router(collections_router)
app.include_router(history_router)
app.include_router(reports_router)
app.include_router(exams_router)


@app.get("/health", tags=["Health"])
def health_check():
    """Simple health-check endpoint."""
    return {"status": "ok", "service": "QuizPrep MVP API"}


@app.get("/admin", include_in_schema=False)
@app.get("/admin/", include_in_schema=False)
def serve_admin_workspace():
    """Serve the standalone Admin Workspace page at /admin."""
    admin_html = FRONTEND_DIR / "admin.html"
    if not admin_html.exists():
        raise HTTPException(status_code=404, detail="Không tìm thấy trang quản trị.")
    return FileResponse(str(admin_html), media_type="text/html")


SPA_ROUTES = ("/exams", "/collections", "/create", "/mix", "/history", "/settings")


def serve_spa_index():
    """Serve the SPA entry page (frontend/index.html) for client-side routes."""
    index_html = FRONTEND_DIR / "index.html"
    if not index_html.exists():
        raise HTTPException(status_code=404, detail="Không tìm thấy trang ứng dụng.")
    return FileResponse(str(index_html), media_type="text/html")


for _spa_path in SPA_ROUTES:
    app.add_api_route(_spa_path, serve_spa_index, methods=["GET"], include_in_schema=False)
    app.add_api_route(f"{_spa_path}/", serve_spa_index, methods=["GET"], include_in_schema=False)


@app.get("/exam/{exam_id}", include_in_schema=False)
@app.get("/exam/{exam_id}/", include_in_schema=False)
def serve_spa_exam_route(exam_id: str):
    """Serve the SPA entry page for /exam/:id so F5 reload works without 404."""
    return serve_spa_index()


@app.get("/collection/{collection_id}", include_in_schema=False)
@app.get("/collection/{collection_id}/", include_in_schema=False)
def serve_spa_collection_route(collection_id: str):
    """Serve the SPA entry page for /collection/:id so F5 reload works without 404."""
    return serve_spa_index()


if FRONTEND_DIR.exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
