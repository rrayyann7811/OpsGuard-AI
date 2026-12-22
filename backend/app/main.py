import logging
import asyncio
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request, Depends, Response
from app import accounts, slo, inbound, notify
from fastapi.exceptions import RequestValidationError
from app.database import initialize_database, seed_services
from app.grouping import Grouping
from app.changes import router as changes_router
from app.incidents import router, write_batch
from app.ingestion import IngestQueue
from app import metrics as request_metrics
from app.writer import writer_owner
from app.retention import cleanup_history, periodic
from app.monitor import ServiceMonitor
from app.redaction import redaction_key
from app.security import BodyLimit
from app.knowledge_store import KnowledgeStore
from app.knowledge_api import router as knowledge_router
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from app.config import get_settings
from app.database import engine
from sqlalchemy.orm import sessionmaker
from app.investigations import router as investigation_router
from app.investigation_worker import InvestigationManager

settings = get_settings()
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app):
    if not settings.auth_required and settings.environment.strip().lower() == "production":
        logger.warning(
            "AUTH_REQUIRED=false in production exposes operational data without login. "
            "Set AUTH_REQUIRED=true before accepting traffic."
        )
    redaction_key(settings)
    if settings.grouping_mode == "template" and engine.dialect.name != "sqlite" and not settings.template_state_path:
        raise RuntimeError("TEMPLATE_STATE_PATH is required for template grouping with a non-SQLite database")
    with writer_owner(engine):
        async with owned_lifespan(app):
            yield


@asynccontextmanager
async def owned_lifespan(app):
    initialize_database(engine)
    factory = sessionmaker(bind=engine)
    notify.validate(factory, settings)
    seed_services(factory, settings)
    cleanup_history(factory, settings)
    request_metrics.cleanup(factory, settings.metrics_retention_days)
    database = engine.url.database
    directory = settings.template_state_path
    if not directory and engine.dialect.name == "sqlite" and database and database != ":memory:":
        directory = database + ".templates"
    grouping = Grouping(directory)
    app.state.knowledge = KnowledgeStore(settings)
    app.state.monitor = ServiceMonitor(settings, factory=factory)
    app.state.investigations = InvestigationManager(settings, factory, app.state.knowledge)
    app.state.investigations.start()
    app.state.config = settings
    app.state.factory = factory
    app.state.ingest = IngestQueue(settings, lambda batch: write_batch(factory, grouping, settings, batch))
    stop = asyncio.Event()
    deliveries = asyncio.create_task(notify.worker(stop, factory, settings))
    budgets = asyncio.create_task(periodic(stop, 30, slo.evaluate, factory, settings))
    history = asyncio.create_task(periodic(stop, 86400, cleanup_history, factory, settings))
    retention = asyncio.create_task(periodic(stop, 3600, request_metrics.cleanup, factory, settings.metrics_retention_days))
    task = asyncio.create_task(app.state.monitor.run()) if settings.monitor_enabled else None
    try:
        yield
    finally:
        stop.set()
        await asyncio.gather(retention, history, budgets, deliveries)
        await app.state.ingest.close()
        await app.state.investigations.stop()
        try:
            app.state.knowledge.close()
        except Exception:
            logger.warning("Knowledge index close failed")
        app.state.monitor.stop()
        if task:
            await task


def access(request: Request, response: Response):
    accounts.enforce(request, response, settings)


app = FastAPI(dependencies=[Depends(access)], docs_url=None, redoc_url=None, openapi_url=None, title=settings.app_name, version="0.1.0", description="Persistent incident monitoring, historical retrieval and read-only investigation orchestration.", lifespan=lifespan)
app.include_router(accounts.router)
app.include_router(slo.router)
app.include_router(inbound.router)
app.include_router(notify.router)
app.include_router(router)
app.include_router(request_metrics.router)
app.include_router(changes_router)
app.include_router(knowledge_router)
app.include_router(investigation_router)
app.add_middleware(BodyLimit, batch_limit=settings.ingest_batch_max_bytes)
app.add_middleware(CORSMiddleware, allow_origins=[] if settings.environment.strip().lower() == "production" else settings.cors_origins, allow_credentials=True, allow_methods=["GET", "PATCH", "POST", "PUT"], allow_headers=["Accept", "Content-Type", "Authorization", "X-CSRF-Token"])


class HealthResponse(BaseModel):
    status: str
    service: str
    version: str
    environment: str
    database: str
    ingest: dict[str, int | float]


@app.get("/api/health", response_model=HealthResponse, tags=["Health"])
def health():
    queue = getattr(app.state, "ingest", None)
    metrics = queue.metrics() if queue and not queue.closing else {}
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except SQLAlchemyError:
        logger.exception("Database health check failed")
        return JSONResponse(status_code=503, content={"detail": "Database unavailable", "ingest": metrics})
    return HealthResponse(status="healthy", service=settings.app_name, version="0.1.0", environment=settings.environment, database="connected",
                          ingest=metrics)


@app.exception_handler(Exception)
async def unhandled_error(request: Request, exc: Exception):
    logger.error("Unhandled API error on %s", request.url.path, exc_info=exc)
    return JSONResponse(status_code=500, content={"detail": "An unexpected error occurred"})


@app.exception_handler(RequestValidationError)
async def invalid_request(request, exc):
    return JSONResponse(status_code=422, content={"detail": "Invalid request", "errors": [{"loc": list(error["loc"]), "type": error["type"]} for error in exc.errors()]})
