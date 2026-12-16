import os
import re
import json
import uuid
import hmac
import hashlib
import secrets
import base64
import logging
import threading
from datetime import datetime
from pathlib import Path
from typing import Optional, List, Dict, Any
from contextlib import asynccontextmanager

from fastapi import FastAPI, UploadFile, File, HTTPException, Request, Depends, Security, status, Header, Query
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse, FileResponse
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials, APIKeyHeader
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from src.ingestion import ingest_pdf_document
from src.search import search_similar_chunks
from src.rag_service import (
    execute_rag_pipeline, execute_sales_rag_pipeline,
    UserNotFoundError, RAGGenerationError,
    CRISIS_REGEX, VAGUE_DISTRESS_REGEX, COURSE_INQUIRY_REGEX,
    build_vague_distress_reply, build_course_inquiry_reply
)
from src.generator import get_generator_service
from src.qdrant_service import get_qdrant_service
from src.document_manager import get_document_manager
from src.ingestion_tracker import get_ingestion_tracker
from src.drive_service import get_drive_service
from src.drive_monitor import get_drive_monitor
from src.logger import get_recent_logs
from src.user_db import get_user_db
from src.embeddings import get_embedding_service
from src.reranker import get_reranker_service
from src.semantic_cache import get_semantic_cache
from src.conversation_memory import get_conversation_memory
from src.session_auth import (
    create_session_token,
    verify_session_token,
    verify_chat_access,
    chat_rate_limiter,
    platform_widget_rate_limiter
)

logger = logging.getLogger("rag_app")
_drive_scan_lock = threading.Lock()

@asynccontextmanager
async def lifespan(app: FastAPI):
    # 0. Production Security Sanity Checks
    is_production = os.getenv("ENVIRONMENT", "").strip().lower() in ("production", "prod")
    rag_api_key = os.getenv("RAG_API_KEY", "").strip()
    if is_production and not rag_api_key:
        error_msg = (
            "CRITICAL SECURITY CONFIGURATION ERROR: ENVIRONMENT is set to 'production' but RAG_API_KEY is unset or empty! "
            "The system refuses to start in an unauthenticated state in production."
        )
        logger.critical(error_msg)
        raise RuntimeError(error_msg)

    allowed_origins_env = os.getenv("ALLOWED_ORIGINS", "*").strip()
    if is_production and allowed_origins_env in ("*", ""):
        logger.warning(
            "[Security Warning] ALLOWED_ORIGINS is set to '*' in production. "
            "It is strongly recommended to restrict CORS to trusted domains (e.g. 'https://doctorsarahhensley.com')."
        )

    # 1. Eager ML Model Pre-warming (prevents cold-start latency & thread race conditions)
    logger.info("Pre-warming ML models (Embeddings & Re-ranker)...")
    try:
        await run_in_threadpool(get_embedding_service)
        await run_in_threadpool(get_reranker_service)
        logger.info("ML models successfully loaded and pre-warmed in memory.")
    except Exception as e:
        logger.warning(f"ML model pre-warming encountered an issue (will load on-demand): {e}")

    # 2. Startup: Start Google Drive monitor if explicitly enabled via environment variable.
    # In production multi-worker deployments (Option A), ENABLE_DRIVE_MONITOR=false for the web API
    # and the monitor runs as a dedicated single-process background worker container (drive_worker).
    enable_monitor = os.getenv("ENABLE_DRIVE_MONITOR", "false").strip().lower() in ("true", "1", "yes")
    monitor = get_drive_monitor()
    if enable_monitor:
        if monitor.drive_service.is_configured():
            logger.info("Starting Google Drive monitor inside web process (ENABLE_DRIVE_MONITOR=true)...")
            monitor.start()
        else:
            logger.warning("ENABLE_DRIVE_MONITOR is true, but Google Drive service is not configured.")
    else:
        logger.info("Drive monitor background thread disabled in web process (ENABLE_DRIVE_MONITOR=false). Running in dedicated worker.")
    yield
    # Shutdown: Stop Google Drive monitor if running
    if monitor.is_running():
        monitor.stop()

ENVIRONMENT = os.getenv("ENVIRONMENT", os.getenv("ENV", "production")).strip().lower()
IS_PROD = ENVIRONMENT in ("production", "prod")
is_production = IS_PROD

app = FastAPI(
    title="Doctor Sarah Hensley AI - Personalized RAG API",
    description=(
        "Personalized Knowledge Retrieval & Question Answering REST API.\n\n"
        "Integrates Qdrant Vector Search (384-dim MiniLM embeddings) with verified customer purchasing "
        "profiles and GPT-4o-mini generation strictly grounded on Dr. Sarah Hensley's knowledge base."
    ),
    version="2.1.0",
    lifespan=lifespan,
    docs_url=None if IS_PROD else "/docs",
    redoc_url=None,
    openapi_url=None if IS_PROD else "/openapi.json"
)

# -----------------------------------------------------------------------------
# CORS Middleware Configuration
# -----------------------------------------------------------------------------
allowed_origins_env = os.getenv("ALLOWED_ORIGINS", "").strip()

trusted_production_origins = [
    "https://doctorsarahhensley.com",
    "https://www.doctorsarahhensley.com",
    "https://dshstaging.doctorsarahhensley.com",
    "https://agent.doctorsarahhensley.com"
]

if allowed_origins_env and allowed_origins_env != "*":
    allowed_origins = [o.strip() for o in allowed_origins_env.split(",") if o.strip()]
elif is_production:
    logger.warning("[Security] Wildcard or empty CORS detected in production. Restricting strictly to trusted practice domains.")
    allowed_origins = trusted_production_origins
else:
    allowed_origins = ["*"]

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# -----------------------------------------------------------------------------
# Authentication & Security
# -----------------------------------------------------------------------------
security_bearer = HTTPBearer(auto_error=False)
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def verify_api_key(
    auth: Optional[HTTPAuthorizationCredentials] = Security(security_bearer),
    api_key: Optional[str] = Security(api_key_header)
):
    """
    Validates API requests using Bearer Token ('Authorization: Bearer <KEY>')
    or Header ('X-API-Key: <KEY>') against the RAG_API_KEY environment variable.
    """
    expected_key = os.getenv("RAG_API_KEY", "").strip()
    if not expected_key:
        logger.error("[Security] RAG_API_KEY is not configured on the server.")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Server misconfigured"
        )

    token = None
    if auth and auth.scheme.lower() == "bearer" and auth.credentials:
        token = auth.credentials.strip()
    elif api_key:
        token = api_key.strip()

    if not token or not secrets.compare_digest(token.encode("utf-8"), expected_key.encode("utf-8")):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized",
            headers={"WWW-Authenticate": "Bearer"}
        )
    return token


# -----------------------------------------------------------------------------
# Consistent Exception Handlers
# -----------------------------------------------------------------------------
@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    errors = exc.errors()
    first_err = errors[0] if errors else {}
    field = first_err.get("loc", [""])[-1]
    msg = first_err.get("msg", "Invalid request")
    
    if field and field not in ["body", ""]:
        error_msg = f"{field} is required" if "missing" in msg.lower() else f"{field}: {msg}"
    else:
        error_msg = msg
        
    return JSONResponse(
        status_code=status.HTTP_400_BAD_REQUEST,
        content={"success": False, "error": error_msg}
    )


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    return JSONResponse(
        status_code=exc.status_code,
        content={"success": False, "error": exc.detail},
        headers=exc.headers
    )


BASE_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
REACT_DIST_DIR = BASE_DIR / "static" / "dist"
if (REACT_DIST_DIR / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=str(REACT_DIST_DIR / "assets")), name="react_assets")


@app.api_route("/", methods=["GET", "HEAD"], response_class=HTMLResponse, include_in_schema=False)
@app.api_route("/dsh-rag", methods=["GET", "HEAD"], response_class=HTMLResponse, include_in_schema=False)
@app.api_route("/dsh-rag/", methods=["GET", "HEAD"], response_class=HTMLResponse, include_in_schema=False)
async def serve_ui(request: Request):
    """
    Renders the modern React/Tailwind Chat Studio UI (or falls back to Jinja template).
    """
    dist_index = REACT_DIST_DIR / "index.html"
    if dist_index.is_file():
        return FileResponse(str(dist_index), media_type="text/html")
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={"is_production": IS_PROD}
    )


# -----------------------------------------------------------------------------
# Request & Response Schemas
# -----------------------------------------------------------------------------
class SearchQueryRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=50000, description="Natural language search query", json_schema_extra={"example": "How to avoid being short-tempered?"})
    top_k: int = Field(default=5, ge=1, le=20, description="Number of top matching chunks to retrieve")
    generate_answer: bool = Field(default=True, description="Whether to synthesize an AI answer using retrieved chunks")
    user_id: Optional[str] = Field(default="admin", description="Authenticated user ID to personalize response with purchase history and past records")
    user_profile: Optional[Dict[str, Any]] = Field(default=None, description="Optional direct customer profile passed from frontend (eliminates database duplication)")
    chat_history: Optional[List[Dict[str, str]]] = Field(default=None, description="Optional conversation turns passed directly from frontend")
    mode: Optional[str] = Field(default="generic", description="Response mode: 'generic', 'sales', or 'platform'")
    conversation_id: Optional[str] = Field(default=None, description="Active conversation tracking identifier for multi-turn chat memory")


class AskRequest(BaseModel):
    user_id: Optional[str] = Field(default="guest", description="Identifies the user asking the question", json_schema_extra={"example": "john"})
    question: str = Field(..., min_length=1, max_length=50000, description="The question asked by the user", json_schema_extra={"example": "How can I stay calm when I have ADHD?"})
    user_profile: Optional[Dict[str, Any]] = Field(default=None, description="Direct customer profile passed from frontend (eliminates database duplication and lookups)")
    chat_history: Optional[List[Dict[str, str]]] = Field(default=None, description="Optional conversational history passed directly from frontend")
    conversation_id: Optional[str] = Field(default=None, description="Allows maintaining conversation history", json_schema_extra={"example": "conv_abc123"})
    session_id: Optional[str] = Field(default=None, description="Allows associating the request with a particular session", json_schema_extra={"example": "sess_xyz789"})
    mode: Optional[str] = Field(default="generic", description="Response mode: 'generic' (clinical), 'sales', or 'platform'")
    folders: Optional[List[str]] = Field(default=None, description="Optional list of clinical subfolders to search ('journals', 'other', 'tools', 'reflections')")
    current_page: Optional[str] = Field(default=None, max_length=256, description="Current page path for contextual Platform Navigation prompts")


class SessionTokenRequest(BaseModel):
    user_id: Optional[str] = Field(default="guest", description="WordPress user ID or username", json_schema_extra={"example": "1042"})
    session_id: Optional[str] = Field(default=None, description="Frontend chat session ID", json_schema_extra={"example": "sess_98765"})
    mode: Optional[str] = Field(default="generic", description="Response lane: 'generic', 'sales', or 'platform'")
    ttl_seconds: Optional[int] = Field(default=7200, ge=60, le=86400, description="Token validity in seconds (default 2 hours = 7200s)")


class SessionTokenResponse(BaseModel):
    success: bool = Field(default=True)
    token: str = Field(..., description="Signed short-lived HMAC-SHA256 session token")
    user_id: str
    session_id: str
    mode: str
    issued_at: int
    expires_at: int
    ttl_seconds: int


class ChatRequest(BaseModel):
    session_id: str = Field(..., description="Unique frontend session ID for conversation tracking", json_schema_extra={"example": "sess_abc123"})
    message: str = Field(..., min_length=1, max_length=50000, description="User question or follow-up prompt", json_schema_extra={"example": "How do I communicate with my partner?"})
    user_id: Optional[str] = Field(default="admin", description="WordPress user ID or persona key")
    user_profile: Optional[Dict[str, Any]] = Field(default=None, description="Direct customer profile passed from frontend")
    chat_history: Optional[List[Dict[str, str]]] = Field(default=None, description="Optional conversation turns passed directly from frontend")
    mode: Optional[str] = Field(default="generic", description="Bot lane: 'generic' (clinical), 'sales', or 'platform'")
    session_token: Optional[str] = Field(default=None, description="Temporary HMAC-SHA256 session token issued by WordPress")
    current_page: Optional[str] = Field(default=None, max_length=256, description="Current page path for contextual Platform Navigation prompts")


class ChatResetRequest(BaseModel):
    session_id: str = Field(..., description="Session ID to clear", json_schema_extra={"example": "sess_abc123"})
    user_id: Optional[str] = Field(default=None, description="Optional user ID")
    mode: Optional[str] = Field(default=None, description="Optional bot lane: 'generic', 'sales', or 'platform'")
    session_token: Optional[str] = Field(default=None, description="Temporary HMAC-SHA256 session token issued by WordPress")


class SourceItem(BaseModel):
    document: str = Field(..., description="Name of the source document in knowledge base", json_schema_extra={"example": "ADHD_Guide.pdf"})
    relevance_score: float = Field(..., description="Cosine / Re-ranking relevance score", json_schema_extra={"example": 0.91})
    page: Optional[int] = Field(default=None, description="Page number where the snippet was found", json_schema_extra={"example": 1})
    chunk_id: Optional[Any] = Field(default=None, description="Chunk sequence identifier", json_schema_extra={"example": 2})


class AskResponse(BaseModel):
    success: bool = Field(default=True, description="Indicates whether the answer was successfully generated")
    user_id: str = Field(..., description="The user ID for whom the response was personalized", json_schema_extra={"example": "john"})
    question: str = Field(..., description="The original question asked", json_schema_extra={"example": "How can I stay calm when I have ADHD?"})
    answer: str = Field(..., description="Personalized answer synthesized by the LLM strictly grounded on knowledge docs and user context")
    answer_html: Optional[str] = Field(default=None, description="Pre-rendered polished HTML version with clean typography, headings, bold styling, and lists")
    sources: List[SourceItem] = Field(default_factory=list, description="List of source documents referenced in the answer")
    conversation_id: Optional[str] = Field(default=None, description="Optional conversation tracking ID")
    session_id: Optional[str] = Field(default=None, description="Optional session tracking ID")


class ErrorResponse(BaseModel):
    success: bool = Field(default=False, description="Always false for error responses")
    error: str = Field(..., description="Description of the error that occurred", json_schema_extra={"example": "question is required"})


class HealthResponse(BaseModel):
    status: str = Field(default="ok", description="Overall health status")
    qdrant: str = Field(..., description="Qdrant vector database status", json_schema_extra={"example": "connected"})
    llm_service: str = Field(..., description="LLM service configuration status", json_schema_extra={"example": "configured"})
    embeddings: str = Field(default="ready", description="Sentence embedding model status", json_schema_extra={"example": "ready"})
    user_database: str = Field(default="ready", description="Customer profile database status", json_schema_extra={"example": "ready (SQLite)"})


@app.get("/health")
async def health_check():
    """
    Health check endpoint returning active statuses for FastAPI, Qdrant,
    Sentence-Transformers embeddings, Google Drive integration, and optional OpenAI.
    In production, details are sanitized to prevent internal topology leakage.
    """
    qdrant = get_qdrant_service()
    generator = get_generator_service()
    drive_service = get_drive_service()
    drive_monitor = get_drive_monitor()
    tracker = get_ingestion_tracker()
    docs = tracker.list_documents()
    ready_count = sum(1 for d in docs if d.get("status") == "READY")

    if IS_PROD:
        return {
            "status": "ok",
            "fastapi": "ok",
            "qdrant": {
                "status": "ok",
                "mode": "Dedicated Vector Store",
                "collection_name": qdrant.collection_name
            },
            "embeddings": {
                "status": "ok",
                "model": "sentence-transformers/all-MiniLM-L6-v2",
                "dimension": 384
            },
            "google_drive": {
                "configured": drive_service.is_configured(),
                "status": "connected" if drive_service.is_configured() else "unconfigured"
            },
            "llm": {
                "configured": generator.is_configured(),
                "status": "ready" if generator.is_configured() else "unconfigured"
            },
            "documents": {
                "total": len(docs),
                "ready": ready_count
            },
            "users_database": {
                "status": "connected"
            },
            "message": "Personalized RAG service is running"
        }

    mode = f"Cloud ({qdrant.url})" if qdrant.url else "Local In-Memory"
    return {
        "status": "ok",
        "fastapi": "ok",
        "qdrant": {
            "status": "ok",
            "mode": mode,
            "collection_name": qdrant.collection_name
        },
        "embeddings": {
            "status": "ok",
            "model": "sentence-transformers/all-MiniLM-L6-v2",
            "dimension": 384
        },
        "google_drive": drive_service.get_status_info(),
        "google_drive_monitor": {
            "running": drive_monitor.is_running(),
            "poll_interval_seconds": drive_monitor.poll_interval,
            "last_scan_time": drive_monitor._last_scan_time
        },
        "llm": {
            "provider": getattr(generator, "provider", "groq"),
            "configured": generator.is_configured(),
            "model": generator.model if generator.is_configured() else None,
            "required_for_ingestion": False
        },
        "openai": {
            "configured": generator.is_configured(),
            "model": generator.model if generator.is_configured() else None,
            "required_for_ingestion": False
        },
        "documents": {
            "total": len(docs),
            "ready": ready_count
        },
        "users_database": get_user_db().get_status(),
        "timezone": "IST (UTC+05:30)",
        "message": "Personalized RAG & Auto-Ingestion service is running"
    }


@app.get("/api/users", dependencies=[Depends(verify_api_key)])
async def list_users():
    """
    Returns list of all registered customer profiles, purchased courses/books,
    and past records for personalization testing.
    """
    user_db = get_user_db()
    return JSONResponse(content={
        "backend": user_db.backend,
        "users": user_db.list_users()
    })


@app.get("/api/users/{user_id}", dependencies=[Depends(verify_api_key)])
async def get_user_profile(user_id: str):
    """
    Returns specific customer profile, purchased courses/books, and past interaction records.
    """
    user_db = get_user_db()
    profile = user_db.get_user_profile(user_id)
    if not profile:
        raise HTTPException(status_code=404, detail=f"User '{user_id}' not found in database.")
    return JSONResponse(content=profile)


@app.get("/api/qdrant/status")
async def get_qdrant_status():
    """
    Returns live connection details and vector counts from the Qdrant database server.
    """
    qdrant = get_qdrant_service()
    is_dedicated = bool(qdrant.url and qdrant.url.lower() != ":memory:")
    
    points_count = 0
    status = "disconnected"
    try:
        info = qdrant.client.get_collection(qdrant.collection_name)
        points_count = info.points_count or 0
        status = "connected"
    except Exception as e:
        status = f"error: {str(e)}"

    return JSONResponse(content={
        "mode": "Dedicated Qdrant Server" if is_dedicated else "Local Embedded Storage",
        "qdrant_url": qdrant.url if is_dedicated else "./qdrant_db (local)",
        "collection_name": qdrant.collection_name,
        "status": status,
        "vector_dimension": 384,
        "total_vectors_in_server": points_count
    })


@app.get("/drive/status", dependencies=[Depends(verify_api_key)])
async def get_drive_status():
    """
    Returns current status of Google Drive integration and background polling monitor.
    Protected endpoint requiring administrative API key authentication.
    """
    monitor = get_drive_monitor()
    return JSONResponse(content=monitor.get_status())


@app.post("/drive/sync", dependencies=[Depends(verify_api_key)])
async def trigger_drive_sync(force: bool = False):
    """
    Manually triggers an immediate scan and auto-ingestion cycle for Google Drive.
    Pass ?force=true to force re-indexing of all existing files.
    """
    monitor = get_drive_monitor()
    result = monitor.scan_and_process(force_reprocess=force)
    return JSONResponse(content=result)


@app.api_route("/api/v1/cache/clear", methods=["GET", "POST"], dependencies=[Depends(verify_api_key)])
async def clear_system_caches():
    """
    Flushes both the in-memory Semantic Query Cache and User Profile Cache.
    Requires authentication via verify_api_key (Bearer token or X-API-Key).
    """
    from src.semantic_cache import get_semantic_cache
    from src.semantic_cache_v2 import get_semantic_cache_v2
    sem_cache = get_semantic_cache()
    sem_cache_v2 = get_semantic_cache_v2()
    user_db = get_user_db()
    
    sem_cache.clear()
    sem_cache_v2.clear()
    user_db.clear_cache()
    
    return JSONResponse(content={
        "success": True,
        "message": "Flushed Semantic Query Cache (V1 & V2) and User Profile Cache successfully."
    })


@app.get("/api/v1/cache/stats", dependencies=[Depends(verify_api_key)], tags=["Cache Admin"])
async def get_cache_v2_stats():
    """Returns authenticated Semantic Cache V2 observability stats and hit-rate alerts."""
    from src.semantic_cache_v2 import get_semantic_cache_v2
    return JSONResponse(content={"success": True, "stats": get_semantic_cache_v2().get_stats()})


@app.post("/api/v1/cache/purge", dependencies=[Depends(verify_api_key)], tags=["Cache Admin"])
async def purge_cache_v2(lane: Optional[str] = None):
    """Purges Semantic Cache V2 globally or for a specific lane (authenticated)."""
    from src.semantic_cache_v2 import get_semantic_cache_v2
    v2 = get_semantic_cache_v2()
    purged = v2.invalidate_lane(lane) if lane else v2.clear()
    return JSONResponse(content={"success": True, "lane": lane or "all", "purged_entries": purged})


@app.get("/documents", dependencies=[Depends(verify_api_key)])
async def list_documents():
    """
    Returns list of all uploaded/ingested documents and their persistent lifecycle statuses.
    Protected endpoint requiring administrative API key authentication.
    """
    tracker = get_ingestion_tracker()
    return JSONResponse(content={"documents": tracker.list_documents()})


@app.get("/documents/{document_id}", dependencies=[Depends(verify_api_key)])
async def get_document_status(document_id: str):
    """
    Returns detailed ingestion status and metadata for a specific document.
    Protected endpoint requiring administrative API key authentication.
    """
    tracker = get_ingestion_tracker()
    doc = tracker.get_document(document_id)
    if not doc:
        raise HTTPException(status_code=404, detail=f"Document with ID '{document_id}' not found.")
    return JSONResponse(content=doc)


@app.get("/logs", dependencies=[Depends(verify_api_key)])
async def get_system_logs(log_type: str = "ingestion", limit: int = 50):
    """
    Returns recent log records formatted in Indian Standard Time (IST).
    Allowed log_type: 'ingestion' or 'application'.
    """
    lines = get_recent_logs(max_lines=min(limit, 200), log_type=log_type)
    return JSONResponse(content={
        "timezone": "IST (UTC+05:30)",
        "log_type": log_type,
        "count": len(lines),
        "lines": lines
    })




@app.post("/upload", dependencies=[Depends(verify_api_key)])
async def upload_document(
    file: UploadFile = File(...),
    category: Optional[str] = Query(None),
    folder_name: Optional[str] = Query(None),
    collection_name: Optional[str] = Query(None)
):
    """
    Automatically executes the complete document ingestion pipeline:
    Validate -> Save & Register -> Extract -> Clean -> Chunk -> Embed -> Store in Qdrant -> Verify -> Mark READY.
    Supports PDF, Word DOCX, and text/transcript files.
    """
    supported_exts = (".pdf", ".docx", ".doc", ".txt", ".md", ".vtt", ".srt")
    if not file.filename or not any(file.filename.lower().endswith(ext) for ext in supported_exts):
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file format. Supported formats: {', '.join(supported_exts)}"
        )

    try:
        contents = await file.read()
        result = await run_in_threadpool(
            ingest_pdf_document,
            file_source=contents,
            filename=file.filename,
            category=category,
            folder_name=folder_name,
            collection_name=collection_name
        )
        return JSONResponse(content=result)
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Document ingestion failed: {str(e)}")


@app.post("/ingest-sample", dependencies=[Depends(verify_api_key)])
async def ingest_sample():
    """
    Ingests the sample PDF located in documents/sample.pdf through the automated pipeline.
    """
    sample_path = BASE_DIR / "documents" / "sample.pdf"
    if not sample_path.exists():
        raise HTTPException(status_code=404, detail="Sample PDF not found at documents/sample.pdf")

    try:
        with open(sample_path, "rb") as f:
            contents = f.read()
        result = ingest_pdf_document(file_source=contents, filename="sample.pdf")
        return JSONResponse(content=result)
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Sample ingestion failed: {str(e)}")


@app.post("/search", dependencies=[Depends(verify_api_key)], include_in_schema=False)
async def search_endpoint(request: SearchQueryRequest):
    """
    Dashboard UI Endpoint: Performs semantic vector search + cross-encoder re-ranking + ChatGPT answer synthesis.
    Reuses the unified execute_rag_pipeline service.
    """
    if not request.query or not request.query.strip():
        raise HTTPException(status_code=400, detail="Search query cannot be empty.")

    try:
        uid = request.user_id or "admin"
        mode = request.mode or "generic"
        rag_res = await run_in_threadpool(
            execute_rag_pipeline,
            query=request.query,
            user_id=uid,
            top_k=request.top_k,
            generate_answer=request.generate_answer,
            mode=mode,
            conversation_id=request.conversation_id,
            user_profile=request.user_profile,
            chat_history=request.chat_history
        )
        return JSONResponse(content={
            "query": rag_res["question"],
            "mode": mode,
            "conversation_id": rag_res.get("conversation_id"),
            "reranked": True,
            "results": rag_res["raw_chunks"],
            "ai_answer": rag_res["answer"] if request.generate_answer else None,
            "ai_answer_html": rag_res.get("answer_html") if request.generate_answer else None,
            "recommended_products": rag_res.get("recommended_products", []),
            "ai_model": rag_res["ai_model"],
            "citations": rag_res["citations"],
            "usage": rag_res["usage"],
            "personalized": rag_res["personalized"],
            "disambiguation_options": rag_res.get("disambiguation_options", []),
            "customer_name": rag_res["user_profile"].get("name") if rag_res["user_profile"] else None,
            "user_profile": rag_res["user_profile"]
        })
    except UserNotFoundError:
        # Fallback to guest context for UI if user not found
        mode = request.mode or "generic"
        rag_res = await run_in_threadpool(
            execute_rag_pipeline,
            query=request.query,
            user_id="guest",
            top_k=request.top_k,
            generate_answer=request.generate_answer,
            mode=mode,
            conversation_id=request.conversation_id,
            user_profile=request.user_profile,
            chat_history=request.chat_history
        )
        return JSONResponse(content={
            "query": rag_res["question"],
            "mode": mode,
            "conversation_id": rag_res.get("conversation_id"),
            "reranked": True,
            "results": rag_res["raw_chunks"],
            "ai_answer": rag_res["answer"],
            "ai_answer_html": rag_res.get("answer_html"),
            "recommended_products": rag_res.get("recommended_products", []),
            "ai_model": rag_res["ai_model"],
            "citations": rag_res["citations"],
            "usage": rag_res["usage"],
            "personalized": False,
            "disambiguation_options": rag_res.get("disambiguation_options", []),
            "customer_name": None,
            "user_profile": rag_res["user_profile"]
        })
    except Exception as e:
        logger.error(f"[Dashboard Search] Error: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Search failed: {str(e)}")


# -----------------------------------------------------------------------------
# REST API v1 Endpoints
# -----------------------------------------------------------------------------
@app.post(
    "/api/v1/ask",
    response_model=AskResponse,
    responses={
        200: {"model": AskResponse, "description": "Successful personalized RAG response"},
        400: {"model": ErrorResponse, "description": "Bad Request / Missing parameters"},
        401: {"model": ErrorResponse, "description": "Unauthorized / Invalid API key"},
        404: {"model": ErrorResponse, "description": "User not found"},
        500: {"model": ErrorResponse, "description": "Internal server / LLM error"}
    },
    tags=["RAG API"],
    summary="Personalized Question Answering via Grounded RAG Pipeline"
)
async def ask_api_v1(
    request: AskRequest,
    _auth: Any = Depends(verify_api_key)
):
    """
    Exposes personalized RAG retrieval & generation for external applications.

    - **user_id**: Identifies the customer profile (e.g. `john`, `sarah`, `guest`)
    - **question**: Natural language query asked by the user
    - **conversation_id**: Optional conversation tracking identifier
    - **session_id**: Optional session tracking identifier
    """
    # Validate question
    if not request.question or not request.question.strip():
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"success": False, "error": "question is required"}
        )
    uid = (request.user_id or "").strip()
    if not uid:
        if request.user_profile and isinstance(request.user_profile, dict):
            uid = str(request.user_profile.get("id") or request.user_profile.get("user_id") or "guest")
        else:
            return JSONResponse(
                status_code=status.HTTP_400_BAD_REQUEST,
                content={"success": False, "error": "user_id is required"}
            )

    try:
        req_mode = request.mode or "generic"
        sid = request.session_id or request.conversation_id
        if (not sid or str(sid).strip() in ("", "default_conv")) and uid == "guest":
            sid = f"sess_{uuid.uuid4().hex}"

        res = await run_in_threadpool(
            execute_rag_pipeline,
            query=request.question,
            user_id=uid,
            top_k=5,
            generate_answer=True,
            mode=req_mode,
            conversation_id=sid,
            folders=request.folders,
            user_profile=request.user_profile,
            chat_history=request.chat_history
        )
        return {
            "success": True,
            "mode": req_mode,
            "user_id": res["user_id"],
            "question": res["question"],
            "answer": res["answer"],
            "answer_html": res.get("answer_html"),
            "sources": res["sources"],
            "disambiguation_options": res.get("disambiguation_options", []),
            "conversation_id": res.get("conversation_id", sid),
            "session_id": sid
        }
    except UserNotFoundError:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"success": False, "error": "User not found"}
        )
    except ValueError as ve:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"success": False, "error": str(ve)}
        )
    except Exception as e:
        logger.error(f"[API v1] /ask failed: {str(e)}", exc_info=True)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"success": False, "error": "Unable to generate an answer"}
        )


@app.post(
    "/api/v1/sales/ask",
    tags=["Sales Bot API"],
    summary="Soft-Consultative Personalized Sales Bot with Unowned Product Recommendations"
)
async def ask_sales_api_v1(
    request: AskRequest,
    _auth: Any = Depends(verify_api_key)
):
    """
    Dedicated Sales Bot Endpoint:
    - Provides compassionate clinical guidance first grounded on knowledge base.
    - Naturally introduces 1-2 relevant unowned courses, books, or consultations.
    - Strictly never pitches products the user already owns in their profile.
    """
    if not request.question or not request.question.strip():
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"success": False, "error": "question is required"}
        )
    uid = (request.user_id or "").strip()
    if not uid:
        if request.user_profile and isinstance(request.user_profile, dict):
            uid = str(request.user_profile.get("id") or request.user_profile.get("user_id") or "guest")
        else:
            return JSONResponse(
                status_code=status.HTTP_400_BAD_REQUEST,
                content={"success": False, "error": "user_id is required"}
            )

    try:
        res = await run_in_threadpool(
            execute_sales_rag_pipeline,
            query=request.question,
            user_id=uid,
            top_k=5,
            generate_answer=True,
            conversation_id=request.conversation_id,
            user_profile=request.user_profile,
            chat_history=request.chat_history
        )
        return {
            "success": True,
            "mode": "sales",
            "user_id": res["user_id"],
            "question": res["question"],
            "answer": res["answer"],
            "answer_html": res.get("answer_html"),
            "recommended_products": res.get("recommended_products", []),
            "sources": res["sources"],
            "conversation_id": request.conversation_id,
            "session_id": request.session_id
        }
    except UserNotFoundError:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"success": False, "error": "User not found"}
        )
    except ValueError as ve:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"success": False, "error": str(ve)}
        )
    except Exception as e:
        logger.error(f"[Sales API v1] /sales/ask failed: {str(e)}", exc_info=True)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"success": False, "error": "Unable to generate an answer"}
        )


# -----------------------------------------------------------------------------
# REST API v1 Specialized Agent Endpoints (Track 4: The AI Dependency Web)
# -----------------------------------------------------------------------------
class AgentChatRequest(BaseModel):
    message: Optional[str] = Field(default=None, description="User question or statement", json_schema_extra={"example": "Where do I find my account settings?"})
    question: Optional[str] = Field(default=None, description="Alternative field for user question")
    user_id: Optional[str] = Field(default="guest", description="User identifier (e.g. 'guest', 'john')")
    session_id: Optional[str] = Field(default=None, description="Unique session ID for conversation tracking", json_schema_extra={"example": "sess_agent_123"})
    conversation_id: Optional[str] = Field(default=None, description="Alternative session identifier")
    user_profile: Optional[Dict[str, Any]] = Field(default=None, description="Direct customer profile passed from frontend")
    chat_history: Optional[List[Dict[str, str]]] = Field(default=None, description="Optional conversation turns passed from frontend")


class AgentChatResponse(BaseModel):
    success: bool = True
    agent: str
    agent_name: str
    session_id: str
    user_id: str
    question: str
    answer: str
    answer_html: Optional[str] = None
    sources: List[Dict[str, Any]] = []
    ai_model: Optional[str] = None
    duration_ms: Optional[float] = None


async def _handle_agent_chat_endpoint(
    request: AgentChatRequest,
    mode: str,
    agent_name: str,
    auth_claims: Optional[Dict[str, Any]] = None
):
    clean_query = (request.message or request.question or "").strip()
    if not clean_query:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"success": False, "error": "message or question is required"}
        )

    # Derive user_id strictly from verified server auth token
    current_uid = (auth_claims.get("user_id") or auth_claims.get("sub") or "").strip() if auth_claims else ""
    is_admin = bool(auth_claims.get("is_admin")) if auth_claims else False
    if is_admin and request.user_id:
        uid = request.user_id.strip()
    elif current_uid:
        uid = current_uid
    else:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: Valid authentication token required.",
            headers={"WWW-Authenticate": "Bearer"}
        )

    sid = request.session_id or request.conversation_id or f"sess_{mode}_{uuid.uuid4().hex[:12]}"

    try:
        res = await run_in_threadpool(
            execute_rag_pipeline,
            query=clean_query,
            user_id=uid,
            top_k=5,
            generate_answer=True,
            mode=mode,
            conversation_id=sid,
            user_profile=request.user_profile if is_admin else None,
            chat_history=request.chat_history if is_admin else None
        )
        return {
            "success": True,
            "mode": mode,
            "agent": mode,
            "agent_name": agent_name,
            "session_id": sid,
            "user_id": res.get("user_id", uid),
            "question": clean_query,
            "answer": res.get("answer"),
            "answer_html": res.get("answer_html"),
            "sources": res.get("sources", []),
            "ai_model": res.get("ai_model"),
            "duration_ms": res.get("duration_ms")
        }
    except UserNotFoundError:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"success": False, "error": "User not found"}
        )
    except Exception as e:
        logger.error(f"[Agent API v1] Agent '{mode}' failed: {str(e)}", exc_info=True)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"success": False, "error": f"Agent '{mode}' unable to generate an answer"}
        )


@app.post(
    "/api/v1/agents/platform",
    tags=["Agent Suite"],
    summary="Platform Agent (Navigation & Site Guidance)"
)
async def platform_agent_endpoint(
    request: AgentChatRequest,
    auth_claims: Dict[str, Any] = Depends(verify_chat_access)
):
    """
    Platform Navigation Agent:
    - Provides step-by-step instructions on locating website features, courses, and account settings.
    - Guides users through password resets, dashboard navigation, and helpdesk resources.
    """
    return await _handle_agent_chat_endpoint(
        request, mode="platform", agent_name="Platform Agent (Navigation)", auth_claims=auth_claims
    )


class PlatformWidgetChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=1000, description="Website or portal navigation question")
    session_id: Optional[str] = Field(default=None, max_length=64, description="Ephemeral widget session ID")
    current_page: Optional[str] = Field(default=None, max_length=256, description="Active page path where the widget was invoked")


def _extract_optional_platform_uid(request: Request) -> Optional[str]:
    """Extracts and cryptographically verifies an optional caller user_id from headers."""
    auth_header = request.headers.get("Authorization", "").strip()
    candidate_token = None
    if auth_header.lower().startswith("bearer "):
        candidate_token = auth_header[7:].strip()
    elif "x-session-token" in request.headers:
        candidate_token = request.headers.get("x-session-token", "").strip()
    elif "x-api-key" in request.headers:
        candidate_token = request.headers.get("x-api-key", "").strip()

    if not candidate_token:
        return None

    master_key = os.getenv("RAG_API_KEY", "").strip()
    if master_key and secrets.compare_digest(candidate_token.encode("utf-8"), master_key.encode("utf-8")):
        return request.headers.get("x-target-user-id", "").strip() or "admin"

    try:
        claims = verify_session_token(candidate_token)
        sub = str(claims.get("sub") or "").strip()
        if sub and sub.lower() not in ("guest", "none", "null"):
            return sub
    except ValueError:
        pass
    return None


def _extract_clean_first_name(profile: Optional[Dict[str, Any]], uid: Optional[str] = None) -> str:
    """Extracts a human-readable first name from a fetched user profile, returning '' when unavailable."""
    if not profile:
        return ""
    raw = str(profile.get("first_name") or profile.get("name") or profile.get("display_name") or "").strip()
    if not raw:
        return ""
    low = raw.lower()
    if (
        low in ("there", "guest", "website visitor", "visitor", "none", "null", "anonymous", "unauthenticated")
        or low.startswith("plat_visitor_")
        or (uid and low == uid.strip().lower() and raw.isdigit())
    ):
        return ""
    if "@" in raw:
        raw = raw.split("@")[0].replace(".", " ").replace("_", " ").title()
    return raw.split()[0] if " " in raw else raw


def _get_platform_suggested_actions(
    current_page: Optional[str],
    query: Optional[str] = None
) -> List[Dict[str, str]]:
    """Returns contextual quick-reply action chips mapped to current_page and query intent."""
    page_low = (current_page or "").lower()
    q_low = (query or "").lower()

    if any(k in page_low for k in ("login", "signin", "sign-in", "lost-password", "reset-password")) or any(
        k in q_low for k in ("password", "login", "log in", "sign in")
    ):
        return [
            {"label": "Reset forgotten password", "prompt": "How do I reset a forgotten password?"},
            {"label": "Check login email mismatch", "prompt": "Why can't I see my account after logging in?"},
            {"label": "Go to course dashboard", "prompt": "How do I open my course dashboard after logging in?"},
            {"label": "Contact support", "prompt": "How do I contact support if my login still fails?"},
        ]

    if any(k in page_low for k in ("billing", "checkout", "order", "payment", "subscription", "receipt")) or any(
        k in q_low for k in ("billing", "receipt", "invoice", "payment", "card", "subscription", "refund")
    ):
        return [
            {"label": "Download order receipt", "prompt": "Where can I download my order receipt or invoice?"},
            {"label": "Update payment card", "prompt": "How do I update my payment method or subscription?"},
            {"label": "Find purchased courses", "prompt": "Where do I access a course right after checkout?"},
            {"label": "Contact billing support", "prompt": "How do I submit a billing support request?"},
        ]

    if any(k in page_low for k in ("course", "lesson", "module", "dashboard", "workbook", "portal", "my-account")) or any(
        k in q_low for k in ("course", "module", "lesson", "workbook", "download", "dashboard")
    ):
        return [
            {"label": "Download PDF workbooks", "prompt": "Where do I download course PDF workbooks and exercises?"},
            {"label": "Course missing from dashboard", "prompt": "What should I check if an enrolled course is missing?"},
            {"label": "Update account details", "prompt": "How do I update my account email or password?"},
            {"label": "View orders & billing", "prompt": "Where can I view my orders and billing details?"},
        ]

    return [
        {"label": "How do I log in?", "prompt": "How do I log into my account?"},
        {"label": "Reset forgotten password", "prompt": "How do I reset a forgotten password?"},
        {"label": "Find courses & workbooks", "prompt": "Where do I find my course dashboard and download workbooks?"},
        {"label": "Billing & support", "prompt": "How do I check my billing receipts or contact support?"},
    ]


@app.get(
    "/api/platform-widget/context",
    tags=["Platform Widget"],
    summary="Fetch Logged-In User Greeting & Page-Aware Quick Actions for Platform Widget"
)
async def platform_widget_context_endpoint(
    request: Request,
    current_page: Optional[str] = Query(default=None, max_length=256)
):
    """
    Resolves the currently logged-in user's first name from MySQL / WordPress API (when authenticated)
    and returns personalized greeting text plus quick-reply action chips mapped to current_page.
    """
    uid = _extract_optional_platform_uid(request)
    first_name = ""
    if uid:
        try:
            user_db = get_user_db()
            profile = await run_in_threadpool(user_db.get_user_profile, uid)
            first_name = _extract_clean_first_name(profile, uid=uid)
        except Exception as e:
            logger.warning(f"[Platform Widget Context] User lookup failed for '{uid}': {e}")

    greeting_line = f"Hello {first_name}!" if first_name else "Hi there!"
    return {
        "success": True,
        "authenticated": bool(uid),
        "user_id": uid,
        "user_first_name": first_name,
        "greeting_line": greeting_line,
        "current_page": current_page or "/",
        "suggested_actions": _get_platform_suggested_actions(current_page),
    }


@app.get(
    "/platform-widget.js",
    tags=["Platform Widget"],
    summary="Embeddable Floating Bottom-Right Platform Chatbot Script",
    include_in_schema=False
)
async def serve_platform_widget_js():
    """Serves the self-contained Shadow DOM floating Platform Help widget for website embedding."""
    widget_path = BASE_DIR / "static" / "platform-widget.js"
    if not widget_path.is_file():
        raise HTTPException(status_code=404, detail="Platform widget script not found.")
    return FileResponse(
        str(widget_path),
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache"}
    )


@app.get(
    "/platform-bot",
    response_class=HTMLResponse,
    tags=["Platform Widget"],
    summary="Dedicated Platform Chatbot Preview & Embed Instructions",
    include_in_schema=False
)
async def serve_platform_bot_page(request: Request):
    """Renders a dedicated standalone page hosting the bottom-right floating Platform Bot widget."""
    return templates.TemplateResponse(
        request=request,
        name="platform_bot.html",
        context={"is_production": IS_PROD}
    )


@app.post(
    "/api/platform-widget/chat",
    tags=["Platform Widget"],
    summary="Public Rate-Limited Endpoint for Bottom-Right Platform Help Widget"
)
async def platform_widget_chat_endpoint(
    body: PlatformWidgetChatRequest,
    request: Request
):
    """
    Strictly scoped Platform Navigation widget endpoint for the floating bottom-right website bot.
    - Hard-locked to mode='platform' (queries only the platform_guide collection).
    - Safe for unauthenticated website visitors (e.g., login/password reset help) with zero PII lookup.
    - Protected by per-IP sliding-window rate limiting; uses verified server-side user profile only when a valid token is supplied.
    """
    clean_msg = body.message.strip()
    if not clean_msg:
        raise HTTPException(status_code=400, detail="message is required")

    raw_sid = (body.session_id or "").strip()
    safe_sid = re.sub(r"[^a-zA-Z0-9_-]", "", raw_sid)[:64]
    sid = safe_sid or f"plat_{uuid.uuid4().hex[:16]}"
    clean_page = (body.current_page or "").strip() or None

    uid = _extract_optional_platform_uid(request)
    resolved_profile: Optional[Dict[str, Any]] = None
    user_first_name = ""

    if uid:
        try:
            user_db = get_user_db()
            fetched = await run_in_threadpool(user_db.get_user_profile, uid)
            if fetched:
                resolved_profile = dict(fetched)
                if clean_page:
                    resolved_profile["current_page"] = clean_page
                user_first_name = _extract_clean_first_name(resolved_profile, uid=uid)
                resolved_profile["first_name"] = user_first_name or "there"
        except Exception as e:
            logger.warning(f"[Platform Widget] Failed profile lookup for '{uid}': {e}")
    else:
        client_ip = (
            request.headers.get("x-forwarded-for", "").split(",")[0].strip()
            or request.headers.get("x-real-ip", "").strip()
            or (request.client.host if request.client else "unknown_ip")
        )
        is_limited, retry_after = platform_widget_rate_limiter.is_limited(client_ip)
        if is_limited:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Rate limit exceeded for platform widget. Please wait a moment and try again.",
                headers={"Retry-After": str(retry_after)}
            )
        uid = f"plat_visitor_{sid}"
        resolved_profile = {
            "user_id": uid,
            "name": "Website Visitor",
            "first_name": "there",
            "current_page": clean_page,
            "courses_purchased": [],
            "books_purchased": [],
            "all_purchases": [],
            "owned_products": [],
            "past_records": [],
            "has_history": False,
        }

    try:
        rag_res = await run_in_threadpool(
            execute_rag_pipeline,
            query=clean_msg,
            user_id=uid,
            top_k=5,
            generate_answer=True,
            mode="platform",
            conversation_id=sid,
            user_profile=resolved_profile,
            chat_history=None
        )
        return {
            "success": True,
            "mode": "platform",
            "session_id": sid,
            "user_first_name": user_first_name,
            "current_page": clean_page or "/",
            "suggested_actions": _get_platform_suggested_actions(clean_page, query=clean_msg),
            "question": clean_msg,
            "answer": rag_res.get("answer"),
            "answer_html": rag_res.get("answer_html"),
            "sources": rag_res.get("sources", []),
            "ai_model": rag_res.get("ai_model"),
            "duration_ms": rag_res.get("duration_ms")
        }
    except Exception as e:
        logger.error(f"[Platform Widget] Error: {str(e)}", exc_info=True)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"success": False, "error": "Platform assistant is temporarily unavailable."}
        )


@app.post(
    "/api/v1/agents/owner",
    tags=["Agent Suite"],
    summary="Owner Agent (Dr. Sarah Hensley Founder Voice)"
)
async def owner_agent_endpoint(
    request: AgentChatRequest,
    auth_claims: Dict[str, Any] = Depends(verify_chat_access)
):
    """
    Owner Agent (Founder Voice):
    - Speaks authentically in Dr. Sarah Hensley's natural 1st-person clinical voice.
    - Answers relationship, attachment, and developmental psychology questions.
    """
    return await _handle_agent_chat_endpoint(
        request, mode="owner", agent_name="Owner Agent (Founder Voice)", auth_claims=auth_claims
    )


@app.post(
    "/api/v1/agents/learning",
    tags=["Agent Suite"],
    summary="Learning Agent (Course Homework & Curriculum Support)"
)
async def learning_agent_endpoint(
    request: AgentChatRequest,
    auth_claims: Dict[str, Any] = Depends(verify_chat_access)
):
    """
    Learning Agent (Course Tutor):
    - Acts as a Socratic study tutor for students enrolled in Dr. Hensley's courses.
    - Provides module citations and guidance hints; strictly never solves homework directly.
    """
    return await _handle_agent_chat_endpoint(
        request, mode="learning", agent_name="Learning Agent (Course Support)", auth_claims=auth_claims
    )


@app.post(
    "/api/v1/agents/coaching",
    tags=["Agent Suite"],
    summary="Coaching Agent (Guided Conflict & Attachment Reflection)"
)
async def coaching_agent_endpoint(
    request: AgentChatRequest,
    auth_claims: Dict[str, Any] = Depends(verify_chat_access)
):
    """
    Coaching Agent (Guided Support):
    - Interactively walks users through conflict de-escalation, the SOLACE framework, and boundary setting.
    - Asks one focused question at a time and maintains strict crisis boundaries.
    """
    return await _handle_agent_chat_endpoint(
        request, mode="coaching", agent_name="Coaching Agent (Guided Support)", auth_claims=auth_claims
    )


class TTSSpeakRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=25000, description="Assistant text to synthesize into speech")
    mode: Optional[str] = Field(default="owner", description="Agent mode (demo scoped to 'owner' unless TTS_ALL_MODES=true)")
    message_id: Optional[str] = Field(default=None, description="Optional client message ID for tracing")


@app.post(
    "/api/v1/tts/stream",
    tags=["Voice TTS"],
    summary="Stream ElevenLabs Speech Audio (Phase 1 - Owner Bot Demo)"
)
async def stream_tts_endpoint(
    request: Request,
    payload: TTSSpeakRequest,
    auth_claims: Dict[str, Any] = Depends(verify_chat_access)
):
    """
    Streams MP3 speech audio from ElevenLabs for Owner Agent responses.
    Protected by chat access auth + IP rate limiter; caches generated clips in memory.
    """
    from src.tts_service import (
        TTSConfigurationError,
        TTSUpstreamError,
        get_tts_service,
        is_tts_all_modes_enabled,
    )

    client_ip = request.client.host if request.client else "unknown"
    is_limited, retry_after = chat_rate_limiter.is_limited(client_ip)
    if is_limited:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded for voice synthesis. Please wait a moment and try again.",
            headers={"Retry-After": str(retry_after)},
        )

    req_mode = (payload.mode or "owner").strip().lower()
    if req_mode != "owner" and not is_tts_all_modes_enabled():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Voice synthesis is currently enabled only for the Owner Agent demo.",
        )

    tts = get_tts_service()
    try:
        audio_iter, cache_hit = await run_in_threadpool(tts.prepare_stream, payload.text, req_mode)
    except TTSConfigurationError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except TTSUpstreamError as exc:
        logger.error(f"[TTS] Upstream ElevenLabs error for user '{auth_claims.get('user_id')}': {exc}")
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc))

    return StreamingResponse(
        audio_iter,
        media_type="audio/mpeg",
        headers={
            "Cache-Control": "no-store",
            "X-TTS-Cache": "HIT" if cache_hit else "MISS",
        },
    )


@app.post(
    "/api/voice/ask",
    tags=["Voice Agent"],
    summary="Voice-Only Push-to-Talk RAG Endpoint"
)
async def voice_ask_endpoint(
    request: Request,
    audio: UploadFile = File(...),
    auth_claims: Dict[str, Any] = Depends(verify_chat_access)
):
    """
    Voice-only endpoint: ElevenLabs Scribe STT -> execute_rag_pipeline(mode='voice')
    -> ElevenLabs eleven_flash_v2_5 TTS MP3 stream.
    """
    import time as _time
    from src.generator import clean_text_for_voice
    from src.rag_service import execute_rag_pipeline
    from src.tts_service import get_tts_service, transcribe_audio

    t_start = _time.perf_counter()
    client_ip = request.client.host if request.client else "unknown"
    is_limited, retry_after = chat_rate_limiter.is_limited(client_ip)
    if is_limited:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded for voice agent.",
            headers={"Retry-After": str(retry_after)},
        )

    max_bytes = 5 * 1024 * 1024
    audio_bytes = await audio.read(max_bytes + 1)
    if len(audio_bytes) > max_bytes:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="Audio upload exceeds 5 MB limit.")

    tts = get_tts_service()
    uid = auth_claims["user_id"]

    try:
        t_stt0 = _time.perf_counter()
        transcript = await run_in_threadpool(
            transcribe_audio,
            audio_bytes,
            audio.filename or "voice.webm",
            audio.content_type or "audio/webm",
        )
        stt_ms = round((_time.perf_counter() - t_stt0) * 1000, 1)

        if not transcript:
            fb = await run_in_threadpool(tts.get_fallback_audio, "silence")
            return StreamingResponse(iter([fb]), media_type="audio/mpeg", headers={"Cache-Control": "no-store", "X-Voice-Fallback": "silence"})

        user_profile = await run_in_threadpool(get_user_db().get_user_profile, uid)
        t_rag0 = _time.perf_counter()
        rag_res = await run_in_threadpool(
            execute_rag_pipeline,
            query=transcript,
            user_id=uid,
            top_k=4,
            mode="voice",
            user_profile=user_profile,
        )
        rag_ms = round((_time.perf_counter() - t_rag0) * 1000, 1)

        raw_answer = rag_res.get("answer") or ""
        is_crisis = rag_res.get("ai_model") == "safety-crisis-guardrail"
        spoken_text = raw_answer if is_crisis else clean_text_for_voice(raw_answer)
        if not spoken_text:
            fb = await run_in_threadpool(tts.get_fallback_audio, "error")
            return StreamingResponse(iter([fb]), media_type="audio/mpeg", headers={"Cache-Control": "no-store", "X-Voice-Fallback": "error"})

        t_tts0 = _time.perf_counter()
        audio_iter, tts_hit = await run_in_threadpool(tts.prepare_stream, spoken_text, "voice")
        tts_ms = round((_time.perf_counter() - t_tts0) * 1000, 1)
        total_ms = round((_time.perf_counter() - t_start) * 1000, 1)
        logger.info(
            f"[VoiceAgent] uid={uid} cache={rag_res.get('cache_status') or ('hit' if rag_res.get('cached') else 'miss')} "
            f"stt_ms={stt_ms} rag_ms={rag_ms} tts_ms={tts_ms} total_ms={total_ms}"
        )
        return StreamingResponse(
            audio_iter,
            media_type="audio/mpeg",
            headers={
                "Cache-Control": "no-store",
                "X-TTS-Cache": "HIT" if tts_hit else "MISS",
                "X-Voice-Cache": str(rag_res.get("cache_status") or ("hit" if rag_res.get("cached") else "miss")),
            },
        )
    except Exception as exc:
        logger.error(f"[VoiceAgent] Error for user '{uid}': {exc}")
        fb = await run_in_threadpool(tts.get_fallback_audio, "error")
        return StreamingResponse(iter([fb]), media_type="audio/mpeg", headers={"Cache-Control": "no-store", "X-Voice-Fallback": "error"})



@app.post(
    "/api/v1/ask/stream",
    tags=["RAG API"],
    summary="Token Streaming Question Answering via Server-Sent Events (SSE)"
)
async def ask_api_v1_stream(
    request: AskRequest,
    _auth: Any = Depends(verify_api_key)
):
    """
    Real-time Token Streaming Endpoint with Concurrent Backend Acceleration:
    - Concurrently resolves user profile and vector search/reranking.
    - Resolves semantic cache hits in <15ms.
    - Streams synthesized tokens in real-time over Server-Sent Events (`text/event-stream`).
    """
    import json
    import concurrent.futures
    if not request.question or not request.question.strip():
        raise HTTPException(status_code=400, detail="question is required")
    uid = (request.user_id or "").strip()
    if not uid:
        if request.user_profile and isinstance(request.user_profile, dict):
            uid = str(request.user_profile.get("id") or request.user_profile.get("user_id") or "guest")
        else:
            raise HTTPException(status_code=400, detail="user_id is required")

    clean_query = request.question.strip()
    req_mode = request.mode or "generic"
    sid = request.session_id or request.conversation_id
    if (not sid or str(sid).strip() in ("", "default_conv")) and uid == "guest":
        sid = f"sess_{uuid.uuid4().hex}"

    user_db = get_user_db()
    cache = get_semantic_cache()
    conv_memory = get_conversation_memory()

    def _stream_static_reply(reply_text: str):
        def _gen():
            words = reply_text.split(" ")
            for i, w in enumerate(words):
                prefix = "" if i == 0 else " "
                yield f"event: token\ndata: {json.dumps({'token': prefix + w})}\n\n"
            done_payload = {
                "success": True,
                "mode": req_mode,
                "user_id": uid,
                "question": clean_query,
                "answer": reply_text,
                "sources": [],
                "conversation_id": sid or request.conversation_id,
                "session_id": sid or request.session_id
            }
            if uid and uid.lower() != "guest" and sid:
                conv_memory.record_turn(
                    user_id=uid,
                    conversation_id=sid,
                    user_query=clean_query,
                    assistant_answer=reply_text,
                    retrieved_chunks=[],
                    mode=req_mode
                )
            yield f"event: done\ndata: {json.dumps(done_payload)}\n\n"

        return StreamingResponse(
            _gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"}
        )

    # 0. Immediate Crisis Safety Guardrail Check (<1ms)
    if CRISIS_REGEX.search(clean_query):
        crisis_text = (
            "If you or someone you know is in acute distress, having thoughts of self-harm, or in an unsafe environment, please know you are not alone and free, confidential support is available 24/7:\n\n"
            "• **National Suicide & Crisis Lifeline**: Call or text **988** (Available 24/7 in the US & Canada).\n"
            "• **The Crisis Text Line**: Text **HOME** to **741741** to connect with a crisis counselor.\n"
            "• **National Domestic Violence Hotline**: Call **1-800-799-SAFE (7233)** or text **START** to **88788**.\n"
            "• **International Resources**: If you are outside the US, please visit [findahelpline.com](https://findahelpline.com) or contact your local emergency services (e.g., 911, 999, 112).\n\n"
            "While I am an AI assistant focused on relationship psychology and attachment theory, your immediate physical and emotional safety comes first. Please reach out to these trained professionals right away."
        )
        logger.warning(f"[Streaming RAG] Crisis safety guardrail triggered for user '{uid}' on query: '{clean_query}'")
        return _stream_static_reply(crisis_text)

    async def _resolve_fast_profile():
        if request.user_profile and isinstance(request.user_profile, dict):
            return request.user_profile
        try:
            return await run_in_threadpool(user_db.get_user_profile, uid)
        except Exception:
            return None

    # 0.5 / 0.7 Fast-path routers matching execute_rag_pipeline (distress & clinical course inquiries)
    if req_mode != "platform" and VAGUE_DISTRESS_REGEX.match(clean_query):
        return _stream_static_reply(build_vague_distress_reply(await _resolve_fast_profile()))

    if req_mode == "generic" and COURSE_INQUIRY_REGEX.search(clean_query):
        return _stream_static_reply(build_course_inquiry_reply(await _resolve_fast_profile()))

    # 1. Resolve Multi-Turn Follow-Ups and Entity Stitching (<0.1ms)
    resolved_query, can_reuse_chunks, cached_chunks = conv_memory.resolve_follow_up(
        user_id=uid,
        conversation_id=sid,
        query=clean_query
    )
    is_follow_up = (resolved_query != clean_query) or can_reuse_chunks

    # 2. Check Semantic Cache V2 FIRST (before Qdrant/BM25/rerank) when enabled
    from src.semantic_cache_v2 import get_semantic_cache_v2, is_cache_v2_enabled
    from src.embeddings import get_embedding_service
    use_v2 = is_cache_v2_enabled()
    cache_v2 = get_semantic_cache_v2() if use_v2 else None

    user_profile = None
    if request.user_profile and isinstance(request.user_profile, dict):
        raw_p = request.user_profile
        clean_name = raw_p.get("name") or raw_p.get("display_name") or raw_p.get("first_name") or uid.capitalize()
        owned = raw_p.get("owned_products") or raw_p.get("purchased_products") or raw_p.get("courses_purchased") or []
        user_profile = {
            "user_id": str(raw_p.get("user_id") or raw_p.get("id") or uid),
            "name": clean_name,
            "first_name": raw_p.get("first_name") or clean_name.split()[0],
            "display_name": clean_name,
            "email": raw_p.get("email") or f"{uid}@example.com",
            "courses_purchased": raw_p.get("courses_purchased") or owned,
            "books_purchased": raw_p.get("books_purchased") or [],
            "all_purchases": owned,
            "owned_products": owned,
            "attachment_style": raw_p.get("attachment_style"),
            "streaks": raw_p.get("streaks") or [],
            "recent_activities": raw_p.get("recent_activities") or [],
            "past_records": raw_p.get("past_records") or [],
            "has_history": bool(owned or raw_p.get("streaks") or raw_p.get("past_records")),
            "backend": "Stateless Request Payload"
        }

    if user_profile is None:
        user_profile = await run_in_threadpool(user_db.get_user_profile, uid)
    if not user_profile:
        fallback_name = uid.split("@")[0].replace(".", " ").replace("_", " ").title() if "@" in uid else uid.capitalize()
        user_profile = {
            "user_id": uid,
            "name": fallback_name,
            "first_name": fallback_name.split()[0] if fallback_name else "Guest",
            "email": f"{uid}@example.com" if "@" not in uid else uid,
            "courses_purchased": [],
            "books_purchased": [],
            "all_purchases": [],
            "owned_products": [],
            "past_records": [],
            "has_history": False,
            "backend": "Graceful Fallback"
        }

    is_greeting = bool(re.match(r"^\s*(?:hi+|hello+|hey+|greetings|howdy|good\s+(?:morning|afternoon|evening|day))[!.,\s]*$", clean_query, re.I))
    is_follow_up_stream = (resolved_query != clean_query) or can_reuse_chunks
    first_name = user_profile.get("first_name") or user_profile.get("name")
    user_tier = "paid" if user_profile.get("owned_products") else "standard"
    q_vec_v2 = None

    if use_v2 and not is_greeting and not is_follow_up_stream:
        hit_v2, q_vec_v2, _ = cache_v2.lookup(
            query_text=clean_query,
            user_id=uid,
            lane=req_mode,
            first_name=first_name,
            tier=user_tier,
            embed_fn=get_embedding_service().embed_query,
        )
        if hit_v2:
            return _stream_static_reply(hit_v2["answer"])

    if can_reuse_chunks and cached_chunks:
        retrieved_chunks = cached_chunks
        query_vector = None
    else:
        search_output = await run_in_threadpool(
            search_similar_chunks,
            query=resolved_query,
            top_k=5,
            mode=req_mode,
            query_vector=q_vec_v2,
        )
        query_vector = search_output.get("query_vector") or q_vec_v2
        retrieved_chunks = search_output.get("results", [])
        disambiguation_options = search_output.get("disambiguation_options", [])

    clean_current_page = (getattr(request, "current_page", None) or "").strip() or None
    if clean_current_page and isinstance(user_profile, dict):
        user_profile = dict(user_profile)
        user_profile["current_page"] = clean_current_page

    cached_result = None
    if not use_v2 and query_vector and not is_greeting:
        cached_result = cache.lookup(query_vector, user_id=uid, mode=req_mode, query_text=clean_query)

    if request.chat_history is not None:
        chat_history = request.chat_history
    else:
        chat_history = conv_memory.get_chat_history(user_id=uid, conversation_id=sid, max_turns=3)
    generator = get_generator_service()

    def event_stream():
        # Handle Instant Cache Hit
        if cached_result:
            cached_ans = cached_result.get("answer", "")
            words = cached_ans.split(" ")
            for i, w in enumerate(words):
                prefix = "" if i == 0 else " "
                yield f"event: token\ndata: {json.dumps({'token': prefix + w})}\n\n"

            done_payload = {
                "success": True,
                "user_id": uid,
                "question": clean_query,
                "answer": cached_ans,
                "answer_html": cached_result.get("answer_html"),
                "sources": cached_result.get("sources", []),
                "disambiguation_options": cached_result.get("disambiguation_options", []),
                "cached": True,
                "cache_similarity": cached_result.get("cache_similarity"),
                "conversation_id": sid,
                "session_id": sid,
                "suggested_actions": _get_platform_suggested_actions(clean_current_page, query=clean_query) if req_mode == "platform" else []
            }
            if cached_ans and not cached_ans.startswith("Error"):
                conv_memory.record_turn(
                    user_id=uid,
                    conversation_id=sid,
                    user_query=clean_query,
                    assistant_answer=cached_ans,
                    retrieved_chunks=cached_result.get("sources", []),
                    mode=req_mode
                )
            yield f"event: done\ndata: {json.dumps(done_payload)}\n\n"
            return

        # Handle Normal LLM Generation Stream
        full_text_accum = []
        for event in generator.generate_answer_stream(
            query=resolved_query if is_follow_up else clean_query,
            retrieved_chunks=retrieved_chunks,
            user_context=user_profile,
            mode=req_mode,
            chat_history=chat_history,
            is_follow_up=is_follow_up
        ):
            if not event.get("done"):
                token = event.get("token", "")
                full_text_accum.append(token)
                yield f"event: token\ndata: {json.dumps({'token': token})}\n\n"
            else:
                full_answer = event.get("full_answer") or event.get("token") or "".join(full_text_accum)
                from src.generator import strip_citation_markers
                full_answer = strip_citation_markers(full_answer)
                # Generate HTML for final output
                answer_html = None
                try:
                    from markdown_it import MarkdownIt
                    md = MarkdownIt("commonmark", {"breaks": True, "html": False})
                    answer_html = md.render(full_answer)
                except Exception:
                    answer_html = full_answer

                # Format clean sources
                sources = []
                for chunk in (retrieved_chunks or []):
                    if not isinstance(chunk, dict):
                        continue
                    doc_name = chunk.get("document_name") or chunk.get("filename") or chunk.get("document") or "Document"
                    try:
                        score = float(chunk.get("rerank_score", chunk.get("score", 0.0)) or 0.0)
                    except (TypeError, ValueError):
                        score = 0.0
                    raw_snippet = chunk.get("text") or chunk.get("snippet") or ""
                    sources.append({
                        "document": doc_name,
                        "relevance_score": round(score, 4),
                        "page": chunk.get("page") or chunk.get("page_number"),
                        "chunk_id": chunk.get("chunk_id"),
                        "snippet": str(raw_snippet)[:320] if raw_snippet else None,
                    })

                done_payload = {
                    "success": True,
                    "mode": req_mode,
                    "user_id": uid,
                    "question": clean_query,
                    "answer": full_answer,
                    "answer_html": answer_html,
                    "personalized": bool(user_profile and user_profile.get("first_name") and user_profile.get("first_name") != "there"),
                    "customer_name": user_profile.get("first_name") if user_profile else None,
                    "recommended_products": event.get("recommended_products", []),
                    "disambiguation_options": disambiguation_options if 'disambiguation_options' in locals() else [],
                    "sources": sources,
                    "conversation_id": sid,
                    "session_id": sid,
                    "suggested_actions": _get_platform_suggested_actions(clean_current_page, query=clean_query) if req_mode == "platform" else []
                }

                # Record turn in conversational memory
                if full_answer and not full_answer.startswith("Error") and not full_answer.startswith("No relevant"):
                    conv_memory.record_turn(
                        user_id=uid,
                        conversation_id=sid,
                        user_query=clean_query,
                        assistant_answer=full_answer,
                        retrieved_chunks=retrieved_chunks,
                        mode=req_mode
                    )

                # Store into semantic cache for subsequent calls (never cache greetings or errors)
                if query_vector and full_answer and not full_answer.startswith("Error") and not is_greeting:
                    if use_v2 and not is_follow_up_stream:
                        v2_payload = dict(done_payload)
                        v2_payload["personalized"] = bool(user_profile and user_profile.get("has_history"))
                        v2_payload["raw_chunks"] = retrieved_chunks
                        cache_v2.store(
                            query_text=clean_query,
                            query_vector=query_vector,
                            user_id=uid,
                            response=v2_payload,
                            lane=req_mode,
                            tier=user_tier,
                            user_profile=user_profile,
                        )
                    elif not use_v2:
                        cache.store(query_vector=query_vector, user_id=uid, response=done_payload, mode=req_mode, query_text=clean_query)

                yield f"event: done\ndata: {json.dumps(done_payload)}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no"
        }
    )



# -----------------------------------------------------------------------------
# Session Authentication Endpoints (T9: WordPress Short-Lived Tokens)
# -----------------------------------------------------------------------------
@app.post(
    "/api/v1/session/token",
    tags=["Session Auth"],
    summary="Generate Short-Lived Chat Session Token (WordPress Backend)",
    response_model=SessionTokenResponse
)
async def create_chat_token_endpoint(
    req: SessionTokenRequest,
    _auth: Any = Depends(verify_api_key)
):
    """
    Called server-to-server by the WordPress PHP backend using RAG_API_KEY.
    Generates a secure, temporary HMAC-SHA256 session token (valid 1-2 hours)
    for visiting WordPress users without exposing the master key in the browser.
    """
    token_data = create_session_token(
        user_id=req.user_id or "guest",
        session_id=req.session_id,
        mode=req.mode or "generic",
        ttl_seconds=req.ttl_seconds or 7200
    )
    return JSONResponse(status_code=200, content=token_data)


class StudioAuthTokenRequest(BaseModel):
    user_id: str
    mode: Optional[str] = "generic"
    ttl_seconds: Optional[int] = 7200


@app.post(
    "/api/auth/token",
    tags=["Session Auth"],
    summary="Generate User Session Token for Web Studio UI"
)
async def generate_user_session_token_endpoint(req: StudioAuthTokenRequest):
    """
    Issues a cryptographically signed HMAC-SHA256 session token for the web studio user.
    Strictly forbids anonymous/guest token generation so every chat is bound to an owner.
    """
    clean_uid = req.user_id.strip()
    if not clean_uid or clean_uid.lower() in ("guest", "none", "null"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A valid non-guest user_id is required to authenticate."
        )

    token_data = create_session_token(
        user_id=clean_uid,
        mode=req.mode or "generic",
        ttl_seconds=req.ttl_seconds or 7200
    )
    return JSONResponse(status_code=200, content=token_data)


# -----------------------------------------------------------------------------
# Dedicated Chat UI Endpoints (with Session ID & Multi-Turn Memory)
# -----------------------------------------------------------------------------
@app.post(
    "/chat",
    tags=["Chat API"],
    summary="Interactive Chat Window Endpoint"
)
async def chat_endpoint(
    request: ChatRequest,
    auth_claims: Dict[str, Any] = Depends(verify_chat_access)
):
    """
    Primary endpoint for the chat interface. Handles session_id and keeps last 5 exchanges in SQLite/MySQL.
    Protected by HMAC-SHA256 session token or master API key.
    T10 Enforced: Ignores client-supplied user_profile and chat_history for public callers.
    Derives user_id strictly from the verified authentication token.
    """
    clean_msg = request.message.strip()
    if not clean_msg:
        raise HTTPException(status_code=400, detail="Message cannot be empty.")

    is_admin = bool(auth_claims.get("is_admin"))

    # Derive user_id ONLY from authenticated token
    uid = auth_claims["user_id"]
    sid = request.session_id or request.conversation_id or f"sess_{uuid.uuid4().hex}"
    req_mode = request.mode or auth_claims.get("mode") or "generic"

    # T10: Enforce Server-Side Truth for user_profile; preserve thread history for multi-turn continuity
    if not is_admin:
        if request.user_profile:
            logger.info(f"[T10 Security] Discarding client-submitted user_profile for user '{uid}'. Loading strictly from MySQL.")
        safe_user_profile = None  # Triggers server-side MySQL query
        safe_chat_history = None  # T10: Ignore client-supplied history; rely on server-side conversation_memory
    else:
        safe_user_profile = request.user_profile
        safe_chat_history = request.chat_history

    try:
        rag_res = await run_in_threadpool(
            execute_rag_pipeline,
            query=clean_msg,
            user_id=uid,
            top_k=5,
            generate_answer=True,
            mode=req_mode,
            conversation_id=sid,
            user_profile=safe_user_profile,
            chat_history=safe_chat_history
        )
        return JSONResponse(
            status_code=200,
            content={
                "success": True,
                "session_id": sid,
                "mode": req_mode,
                "user_id": uid,
                "question": rag_res["question"],
                "answer": rag_res["answer"],
                "answer_html": rag_res.get("answer_html"),
                "sources": rag_res.get("sources", []),
                "recommended_products": rag_res.get("recommended_products", []),
                "disambiguation_options": rag_res.get("disambiguation_options", []),
                "ai_model": rag_res.get("ai_model"),
                "usage": rag_res.get("usage"),
                "cached": rag_res.get("cached", False),
                "cache_similarity": rag_res.get("cache_similarity"),
                "stage_timings": rag_res.get("stage_timings"),
                "system_metrics": rag_res.get("system_metrics"),
                "duration_ms": rag_res.get("duration_ms")
            },
            headers={"X-Session-ID": sid}
        )
    except UserNotFoundError:
        rag_res = await run_in_threadpool(
            execute_rag_pipeline,
            query=clean_msg,
            user_id=uid,
            top_k=5,
            generate_answer=True,
            mode=req_mode,
            conversation_id=sid,
            user_profile=safe_user_profile,
            chat_history=safe_chat_history
        )
        return JSONResponse(
            status_code=200,
            content={
                "success": True,
                "session_id": sid,
                "mode": req_mode,
                "user_id": uid,
                "question": rag_res["question"],
                "answer": rag_res["answer"],
                "answer_html": rag_res.get("answer_html"),
                "sources": rag_res.get("sources", []),
                "recommended_products": rag_res.get("recommended_products", []),
                "disambiguation_options": rag_res.get("disambiguation_options", []),
                "ai_model": rag_res.get("ai_model"),
                "usage": rag_res.get("usage"),
                "cached": rag_res.get("cached", False),
                "cache_similarity": rag_res.get("cache_similarity"),
                "stage_timings": rag_res.get("stage_timings"),
                "system_metrics": rag_res.get("system_metrics"),
                "duration_ms": rag_res.get("duration_ms")
            },
            headers={"X-Session-ID": sid}
        )
    except Exception as e:
        logger.error(f"[Chat Endpoint] Error: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Chat generation failed: {str(e)}")


@app.post(
    "/chat/stream",
    tags=["Chat API"],
    summary="Interactive Chat SSE Streaming Endpoint"
)
async def chat_stream_endpoint(
    request: ChatRequest,
    auth_claims: Dict[str, Any] = Depends(verify_chat_access)
):
    """
    Streaming chat endpoint for the UI. Streams tokens live and records turn under session_id.
    Protected by HMAC-SHA256 session token or master API key.
    Derives user_id strictly from the verified authentication token.
    """
    clean_msg = request.message.strip()
    if not clean_msg:
        raise HTTPException(status_code=400, detail="Message cannot be empty.")

    is_admin = bool(auth_claims.get("is_admin"))

    # Derive user_id strictly from verified server auth token
    uid = auth_claims["user_id"]
    sid = request.session_id or request.conversation_id or f"sess_{uuid.uuid4().hex}"
    req_mode = request.mode or auth_claims.get("mode") or "generic"

    # T10: Enforce Server-Side Truth for user_profile; preserve thread history for multi-turn continuity
    if not is_admin:
        if request.user_profile:
            logger.info(f"[T10 Security] Discarding client-submitted user_profile for user '{uid}'. Loading strictly from MySQL.")
        safe_user_profile = None
        safe_chat_history = None  # T10: Ignore client-supplied history; rely on server-side conversation_memory
    else:
        safe_user_profile = request.user_profile
        safe_chat_history = request.chat_history

    ask_req = AskRequest(
        user_id=uid,
        question=clean_msg,
        conversation_id=sid,
        session_id=sid,
        mode=req_mode,
        user_profile=safe_user_profile,
        chat_history=safe_chat_history,
        current_page=request.current_page
    )
    return await ask_api_v1_stream(ask_req)


@app.post(
    "/chat/reset",
    tags=["Chat API"],
    summary="Reset Chat Session History"
)
@app.delete(
    "/chat/reset",
    tags=["Chat API"],
    summary="Reset Chat Session History"
)
async def chat_reset_endpoint(
    request: Request,
    auth_claims: Dict[str, Any] = Depends(verify_chat_access)
):
    """
    Clears memory and database turns for the session.
    Strictly scoped to the authenticated caller's own chat session.
    Returns 404 if the session belongs to another user or does not exist.
    """
    current_uid = auth_claims["user_id"]
    sid = None
    try:
        body = await request.json()
        if isinstance(body, dict):
            sid = body.get("session_id")
    except Exception:
        pass

    if not sid:
        sid = request.query_params.get("session_id")

    if not sid:
        raise HTTPException(status_code=400, detail="session_id is required to reset chat session.")

    conv_memory = get_conversation_memory()
    deleted = conv_memory.delete_session(user_id=current_uid, conversation_id=sid)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Chat session '{sid}' not found."
        )

    return JSONResponse(status_code=200, content={
        "success": True,
        "message": f"Chat session '{sid}' reset successfully.",
        "session_id": sid
    })


@app.get(
    "/api/chat/sessions",
    tags=["Chat API"],
    summary="List Recent Chat Sessions for Current Authenticated User"
)
async def list_chat_sessions_endpoint(
    limit: int = 50,
    mode: Optional[str] = None,
    q: Optional[str] = None,
    search: Optional[str] = None,
    auth_claims: Dict[str, Any] = Depends(verify_chat_access)
):
    """
    Returns recent conversation sessions strictly for the authenticated user_id,
    optionally filtered by bot mode ('generic', 'sales', or 'platform') and safe parameterized search query.
    Derives user_id solely from the verified token; ignores client query parameters.
    """
    current_uid = auth_claims["user_id"]
    conv_memory = get_conversation_memory()
    sessions = conv_memory.get_recent_sessions(
        user_id=current_uid,
        limit=limit,
        mode=mode,
        search_query=q or search
    )
    return JSONResponse(status_code=200, content={
        "success": True,
        "count": len(sessions),
        "sessions": sessions
    })


class RenameSessionRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=120, description="New conversation thread title")


@app.patch(
    "/api/chat/sessions/{session_id}",
    tags=["Chat API"],
    summary="Rename a Specific Chat Session for Current User"
)
@app.put(
    "/api/chat/sessions/{session_id}",
    tags=["Chat API"],
    summary="Rename a Specific Chat Session for Current User"
)
async def rename_chat_session_endpoint(
    session_id: str,
    body: RenameSessionRequest,
    auth_claims: Dict[str, Any] = Depends(verify_chat_access)
):
    """
    Renames a specific chat session owned strictly by the authenticated caller.
    Returns 404 if the session belongs to another user or does not exist.
    """
    current_uid = auth_claims["user_id"]
    conv_memory = get_conversation_memory()
    updated_title = conv_memory.rename_session(
        user_id=current_uid,
        conversation_id=session_id,
        title=body.title
    )
    if not updated_title:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Chat session '{session_id}' not found."
        )

    return JSONResponse(status_code=200, content={
        "success": True,
        "session_id": session_id,
        "title": updated_title
    })


@app.delete(
    "/api/chat/sessions/{session_id}",
    tags=["Chat API"],
    summary="Delete a Specific Chat Session for Current User"
)
async def delete_chat_session_endpoint(
    session_id: str,
    auth_claims: Dict[str, Any] = Depends(verify_chat_access)
):
    """
    Deletes a specific chat session belonging to the authenticated caller.
    Returns 404 (Not Found) if session belongs to another user or doesn't exist.
    """
    current_uid = auth_claims["user_id"]
    conv_memory = get_conversation_memory()
    deleted = conv_memory.delete_session(user_id=current_uid, conversation_id=session_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Chat session '{session_id}' not found."
        )

    return JSONResponse(status_code=200, content={
        "success": True,
        "message": f"Session '{session_id}' deleted successfully.",
        "session_id": session_id
    })


@app.delete(
    "/api/chat/sessions",
    tags=["Chat API"],
    summary="Clear All Chat Sessions for Current Authenticated User"
)
async def delete_all_chat_sessions_endpoint(
    mode: Optional[str] = None,
    auth_claims: Dict[str, Any] = Depends(verify_chat_access)
):
    """
    Deletes all chat sessions belonging strictly to the authenticated caller,
    optionally scoped to a single bot mode ('generic', 'sales', or 'platform').
    """
    current_uid = auth_claims["user_id"]
    conv_memory = get_conversation_memory()
    deleted_count = conv_memory.delete_all_sessions(user_id=current_uid, mode=mode)
    return JSONResponse(status_code=200, content={
        "success": True,
        "deleted_count": deleted_count,
        "mode": mode
    })


@app.get(
    "/api/chat/history",
    tags=["Chat API"],
    summary="Get conversation history for session"
)
async def get_chat_history_endpoint(
    session_id: str,
    mode: Optional[str] = None,
    auth_claims: Dict[str, Any] = Depends(verify_chat_access)
):
    """
    Returns recent multi-turn conversation turns for the active session,
    optionally filtered by bot mode ('generic', 'sales', or 'platform').
    Strictly verifies ownership: Returns 404 if session belongs to another user or does not exist.
    """
    current_uid = auth_claims["user_id"]
    conv_memory = get_conversation_memory()

    turns = conv_memory.get_session_turns(user_id=current_uid, conversation_id=session_id, limit=60, mode=mode)
    if not turns and not mode:
        history = conv_memory.get_chat_history(user_id=current_uid, conversation_id=session_id, max_turns=30)
        if history:
            turns = history

    if not turns:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Chat session '{session_id}' not found."
        )

    return JSONResponse(status_code=200, content={
        "session_id": session_id,
        "user_id": current_uid,
        "turns": turns
    })


@app.get(
    "/api/chats/{thread_id}/messages",
    tags=["Chat API"],
    summary="Re-hydrate thread messages for a specific conversation thread"
)
async def get_thread_messages_endpoint(
    thread_id: str,
    mode: Optional[str] = None,
    limit: int = 100,
    auth_claims: Dict[str, Any] = Depends(verify_chat_access)
):
    """
    Returns persisted messages for thread_id belonging strictly to the authenticated caller.
    Used for tab-reload state re-hydration and thread switching. Returns 404 if missing or unowned.
    """
    current_uid = auth_claims["user_id"]
    conv_memory = get_conversation_memory()

    turns = conv_memory.get_session_turns(
        user_id=current_uid,
        conversation_id=thread_id,
        limit=limit,
        mode=mode
    )
    if not turns and not mode:
        history = conv_memory.get_chat_history(user_id=current_uid, conversation_id=thread_id, max_turns=50)
        if history:
            turns = history

    if not turns:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Chat session '{thread_id}' not found."
        )

    return JSONResponse(status_code=200, content={
        "success": True,
        "thread_id": thread_id,
        "session_id": thread_id,
        "user_id": current_uid,
        "turns": turns,
        "messages": turns
    })


@app.get(
    "/api/system/stats",
    tags=["System Health"],
    summary="Get real-time system stats and database counts"
)
@app.get(
    "/api/stats",
    tags=["System Health"],
    summary="Get real-time system stats (/api/stats alias)"
)
async def get_system_stats():
    """
    Returns live MySQL table counts, cache metrics, and system status for the UI inspector.
    """
    user_db = get_user_db()
    cache = get_semantic_cache()

    mysql_counts = {}
    if getattr(user_db, "has_mysql", False):
        try:
            with user_db._get_mysql_conn() as conn:
                with conn.cursor() as cur:
                    for tbl in ("users", "purchases", "past_records", "conversation_turns"):
                        cur.execute(f"SELECT COUNT(*) as cnt FROM {tbl}")
                        res = cur.fetchone()
                        mysql_counts[tbl] = res.get("cnt") if isinstance(res, dict) else res[0]
        except Exception:
            pass

    return JSONResponse(status_code=200, content={
        "status": "ok",
        "backend": user_db.backend,
        "mysql_counts": mysql_counts,
        "cache_entries": len(getattr(cache, "_cache", {}))
    })


@app.get(
    "/api/database/table/{table_name}",
    dependencies=[Depends(verify_api_key)],
    tags=["Database Explorer"],
    summary="Get records from a MySQL table in tabular form"
)
async def get_database_table(table_name: str, limit: int = 200, offset: int = 0):
    """
    Returns column metadata and rows from the requested MySQL table for interactive tabular viewing.
    """
    allowed_tables = {"users", "purchases", "past_records", "conversation_turns"}
    clean_table = table_name.strip().lower()
    if clean_table not in allowed_tables:
        raise HTTPException(status_code=400, detail=f"Invalid table name. Allowed tables: {list(allowed_tables)}")

    user_db = get_user_db()
    if not getattr(user_db, "has_mysql", False):
        raise HTTPException(status_code=503, detail="MySQL connection is not active")

    try:
        with user_db._get_mysql_conn() as conn:
            with conn.cursor() as cur:
                # Count total
                cur.execute(f"SELECT COUNT(*) AS total FROM `{clean_table}`")
                res_cnt = cur.fetchone()
                total = res_cnt.get("total", 0) if isinstance(res_cnt, dict) else res_cnt[0]

                # Fetch column info
                cur.execute(f"DESCRIBE `{clean_table}`")
                columns = [row["Field"] for row in cur.fetchall()]

                # Ordering
                if clean_table == "conversation_turns":
                    order_clause = "ORDER BY id DESC"
                elif clean_table in ("purchases", "past_records"):
                    order_clause = "ORDER BY id DESC"
                else:
                    order_clause = "ORDER BY created_at DESC, id ASC"

                cur.execute(f"SELECT * FROM `{clean_table}` {order_clause} LIMIT %s OFFSET %s", (min(limit, 500), max(offset, 0)))
                rows = cur.fetchall()

                # Serialize dates & datetimes
                formatted_rows = []
                for r in rows:
                    row_dict = {}
                    for col in columns:
                        val = r.get(col)
                        if hasattr(val, "strftime"):
                            val = val.strftime("%Y-%m-%d %H:%M:%S")
                        elif isinstance(val, (bytes, bytearray)):
                            val = val.decode("utf-8", errors="replace")
                        row_dict[col] = val
                    formatted_rows.append(row_dict)

                return JSONResponse(status_code=200, content={
                    "status": "success",
                    "table": clean_table,
                    "total": total,
                    "columns": columns,
                    "rows": formatted_rows
                })
    except Exception as e:
        logger.error(f"[Database Explorer] Failed to query `{clean_table}`: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed querying table `{clean_table}`: {str(e)}")


@app.post(
    "/api/webhooks/woocommerce",
    tags=["WooCommerce Integration"],
    summary="WooCommerce Real-Time Order & Customer Webhook"
)
@app.post(
    "/sync",
    tags=["WooCommerce Integration"],
    summary="WooCommerce Real-Time Webhook (/sync alias)"
)
@app.post(
    "/reconcile",
    tags=["WooCommerce Integration"],
    summary="WooCommerce Reconciliation Webhook (/reconcile alias)"
)
@app.post(
    "/api/v1/woocommerce/webhook",
    tags=["WooCommerce Integration"],
    summary="WooCommerce Real-Time Order & Customer Webhook (Legacy Route)"
)
async def woocommerce_webhook(request: Request):
    """
    Receives real-time push events from WooCommerce (Customer Created, Customer Updated, Order Created, Order Updated).
    Cryptographically verifies the HMAC-SHA256 signature, syncs users and orders directly to MySQL,
    and appends event telemetry to logs/sync.log.
    """
    raw_body = await request.body()
    secret = os.getenv("WC_WEBHOOK_SECRET", "").strip()

    # 1. Cryptographic HMAC-SHA256 Signature Verification (Fail-Closed)
    if not secret:
        logger.error("[WooCommerce Webhook] Server Configuration Error: WC_WEBHOOK_SECRET is not configured. Webhook rejected.")
        raise HTTPException(status_code=500, detail="Server webhook secret is not configured")

    signature = request.headers.get("x-wc-webhook-signature", "").strip()
    if not signature:
        logger.warning("[WooCommerce Webhook] Unauthorized: Missing x-wc-webhook-signature header.")
        raise HTTPException(status_code=401, detail="Missing webhook signature header")

    expected_sig = base64.b64encode(hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).digest()).decode("utf-8")
    if not hmac.compare_digest(signature, expected_sig):
        logger.warning(f"[WooCommerce Webhook] Unauthorized: Invalid HMAC signature. Received='{signature}'")
        raise HTTPException(status_code=401, detail="Invalid webhook signature")

    # 2. Parse Payload & Headers
    topic = request.headers.get("x-wc-webhook-topic", "").strip().lower()
    resource = request.headers.get("x-wc-webhook-resource", "").strip().lower()
    webhook_id = request.headers.get("x-wc-webhook-id", "")

    try:
        payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON payload")

    # 3. Handle WordPress Test Ping
    if not payload or payload.get("webhook_id") or topic in ("ping", "webhook.ping"):
        logger.info(f"[WooCommerce Webhook] Acknowledged WordPress test ping (ID: {webhook_id or payload.get('webhook_id')})")
        return JSONResponse(status_code=200, content={
            "status": "success",
            "message": "Webhook ping verified successfully",
            "webhook_id": webhook_id or payload.get("webhook_id")
        })

    user_db = get_user_db()
    sync_log_path = Path(__file__).resolve().parent / "logs" / "sync.log"
    timestamp_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S,%f")[:-3]

    try:
        # 4. Route Customer Created / Updated Events
        if "customer" in topic or resource == "customer" or ("username" in payload and "line_items" not in payload):
            profile = user_db.ingest_woocommerce_customer_webhook(payload)
            log_line = f"{timestamp_str} [INFO] [WEBHOOK] New Customer Joined: {profile.get('name')} ({profile.get('email')})\n"
            try:
                with open(sync_log_path, "a", encoding="utf-8") as lf:
                    lf.write(log_line)
            except Exception:
                pass
            logger.info(f"[WooCommerce Webhook] Synced new customer: {profile.get('name')} ({profile.get('email')})")
            return JSONResponse(status_code=200, content={
                "status": "success",
                "event": "customer.created",
                "user_id": profile.get("user_id"),
                "name": profile.get("name"),
                "email": profile.get("email")
            })

        # 5. Route Order Created / Updated Events
        profile = user_db.ingest_woocommerce_order_webhook(payload)
        order_id = payload.get("id")
        order_status = payload.get("status", "completed")
        purchases_count = len(profile.get("all_purchases", []))
        log_line = f"{timestamp_str} [INFO] [WEBHOOK] Order #{order_id} ({order_status}): {profile.get('name')} ({profile.get('email')}) - {purchases_count} items active\n"
        try:
            with open(sync_log_path, "a", encoding="utf-8") as lf:
                lf.write(log_line)
        except Exception:
            pass

        logger.info(f"[WooCommerce Webhook] Synced order #{order_id} ({order_status}) for {profile.get('name')}")
        return JSONResponse(status_code=200, content={
            "status": "success",
            "event": "order.updated",
            "order_id": order_id,
            "order_status": order_status,
            "user_id": profile.get("user_id"),
            "email": profile.get("email"),
            "purchases_count": purchases_count
        })

    except Exception as e:
        logger.error(f"[WooCommerce Webhook] Error processing payload: {str(e)}", exc_info=True)
        return JSONResponse(status_code=200, content={
            "status": "skipped",
            "reason": str(e)
        })


@app.post(
    "/drive/webhook",
    tags=["Google Drive Ingestion"],
    summary="Google Drive Push Notification Webhook"
)
@app.post(
    "/api/v1/drive/webhook",
    tags=["Google Drive Ingestion"],
    summary="Google Drive Push Notification Webhook"
)
async def google_drive_webhook(request: Request):
    """
    Receives instant push notifications from Google Drive Watch API.
    When a file is uploaded, modified, or deleted in the target Drive folder,
    Google sends a webhook notification here, triggering instant ingestion.
    Enforces channel token verification and atomic execution lock against DoS.
    """
    headers = dict(request.headers)
    resource_state = headers.get("x-goog-resource-state", "unknown")
    channel_id = headers.get("x-goog-channel-id", "")
    message_number = headers.get("x-goog-message-number", "")

    # 1. Channel Secret Token Verification
    expected_token = os.getenv("DRIVE_WEBHOOK_TOKEN", os.getenv("GOOGLE_DRIVE_WEBHOOK_TOKEN", "")).strip()
    received_token = headers.get("x-goog-channel-token", "").strip()

    if expected_token:
        if not received_token:
            logger.warning("[Google Drive Webhook] Unauthorized: Missing X-Goog-Channel-Token header.")
            raise HTTPException(status_code=401, detail="Missing X-Goog-Channel-Token header")
        if not hmac.compare_digest(received_token, expected_token):
            logger.warning("[Google Drive Webhook] Unauthorized: Invalid X-Goog-Channel-Token.")
            raise HTTPException(status_code=401, detail="Invalid channel token")
    else:
        is_prod = os.getenv("ENVIRONMENT", os.getenv("ENV", "")).strip().lower() in ("production", "prod")
        if is_prod:
            logger.error("[Google Drive Webhook] Server Configuration Error: DRIVE_WEBHOOK_TOKEN is not configured in production.")
            raise HTTPException(status_code=500, detail="Server webhook channel token is not configured")
        else:
            logger.warning("[Google Drive Webhook] DRIVE_WEBHOOK_TOKEN is not configured. Webhook channel token validation skipped in non-prod.")

    logger.info(
        f"[Google Drive Webhook] Notification received: state='{resource_state}', channel='{channel_id}', msg='{message_number}'"
    )

    if resource_state.lower() == "sync":
        return JSONResponse(status_code=200, content={"status": "sync_acknowledged"})

    # 2. Non-blocking Atomic Execution Lock (Prevents DoS thread exhaustion)
    acquired = _drive_scan_lock.acquire(blocking=False)
    if not acquired:
        logger.info(
            f"[Google Drive Webhook] Active scan in progress. Debouncing duplicate notification (msg='{message_number}')."
        )
        return JSONResponse(
            status_code=200,
            content={
                "status": "scan_already_in_progress",
                "message": "A document ingestion scan is already actively executing. Request debounced.",
                "state": resource_state
            }
        )

    def _run_scan_with_lock():
        try:
            monitor = get_drive_monitor()
            monitor.scan_and_process()
        except Exception as e:
            logger.error(f"[Google Drive Webhook] Background ingestion scan error: {e}", exc_info=True)
        finally:
            _drive_scan_lock.release()

    threading.Thread(target=_run_scan_with_lock, name="DriveWebhookIngestion", daemon=True).start()

    return JSONResponse(status_code=200, content={"status": "ingestion_triggered", "state": resource_state})


@app.get(
    "/api/v1/health",
    response_model=HealthResponse,
    tags=["RAG API"],
    summary="Health check for REST API and dependencies"
)
async def health_api_v1():
    """
    Returns dependency availability (Qdrant, LLM service, embeddings, customer database)
    without exposing credentials or sensitive internals.
    """
    qdrant = get_qdrant_service()
    generator = get_generator_service()
    user_db = get_user_db()
    
    qdrant_status = "connected"
    try:
        qdrant.client.get_collection(qdrant.collection_name)
    except Exception:
        qdrant_status = "disconnected"

    return {
        "status": "ok",
        "qdrant": qdrant_status,
        "llm_service": "configured" if generator.is_configured() else "not configured",
        "embeddings": "ready",
        "user_database": f"ready ({user_db.backend})"
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app:app", host="127.0.0.1", port=8000, reload=True)

