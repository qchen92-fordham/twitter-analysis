"""
Twitter Insights Platform — FastAPI application entry point.

Startup:
  1. Create data/ directory for SQLite.
  2. Initialise database tables.
  3. Spawn background processor worker.

Shutdown:
  Cancel worker (it flushes partial batch before exiting).
"""

from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.config import settings
from app.database import init_db
from app.processor import processor_worker
from app.routers import conversations, insights

logging.basicConfig(
    level=logging.DEBUG if settings.debug else logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

os.makedirs("data", exist_ok=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Initialising database …")
    await init_db()
    logger.info("Database ready.")

    task = asyncio.create_task(processor_worker(), name="processor_worker")
    logger.info("Background processor started.")

    yield

    logger.info("Shutting down background processor …")
    task.cancel()
    try:
        await asyncio.wait_for(asyncio.shield(task), timeout=10)
    except (asyncio.CancelledError, asyncio.TimeoutError):
        pass
    logger.info("Shutdown complete.")


app = FastAPI(
    title=settings.app_title,
    version=settings.app_version,
    description=(
        "Async platform that ingests X/Twitter conversations, "
        "analyses them with Grok (sentiment, topic clustering), "
        "and exposes queryable insights via REST."
    ),
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Routers already contain /api/v1 prefix — no extra prefix here
app.include_router(conversations.router)
app.include_router(insights.router)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.error("Unhandled exception: %s", exc, exc_info=True)
    return JSONResponse(
        status_code=500,
        content={"error": "internal_server_error", "details": str(exc)},
    )


@app.get("/health", tags=["system"])
async def health() -> dict:
    return {"status": "ok", "version": settings.app_version}


@app.get("/", tags=["system"])
async def root() -> dict:
    return {
        "name": settings.app_title,
        "version": settings.app_version,
        "docs": "/docs",
        "health": "/health",
    }
