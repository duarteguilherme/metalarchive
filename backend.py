import os

# Must be set before any transformers/sentence-transformers/tokenizers import
# (aitools/*) - the tokenizers Rust thread pool can deadlock when the parent
# process later spawns threads (e.g. FastAPI's run_in_threadpool) otherwise.
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
# Bounds the "is the cached model up to date" HTTP check huggingface_hub does
# on every load - a flaky/slow network otherwise stalls model loading (and
# with it, scraping new posts) far past the point of just using the cache.
# Only affects that check, not genuine downloads of an uncached model.
os.environ.setdefault("HF_HUB_ETAG_TIMEOUT", "3")

import logging
import logging.config
from logging_config import LOGGING_CONFIG

logging.config.dictConfig(LOGGING_CONFIG)

# logger = logging.getLogger(__name__)
logger = logging.getLogger("uvicorn.info")

logging.getLogger('apscheduler').setLevel(logging.INFO)

import os
from contextlib import asynccontextmanager
from datetime import datetime

import uvicorn
from apscheduler.schedulers.background import BackgroundScheduler
from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from prometheus_client import generate_latest, CONTENT_TYPE_LATEST
from starlette.middleware.cors import CORSMiddleware
from starlette.responses import Response

from api import subscribers, reports, posts, updater, tags
from api.updater import update_data

from environment.media import MEDIA_PATH, MEDIA_URL_PREFIX
from metrics.middleware import MetricsMiddleware
from metrics.freshness import register_freshness_collector
from storage_client.db_sync import SessionLocal

# from storage_client.models import SessionLocal

# load_dotenv()

# context.config.set_main_option('sqlalchemy.url', os.getenv('DATABASE_URL'))




# def heartbeat():
#     logger.info(datetime.now())

# todo: Daily report to push into telegram chat


def scheduled_update():
    logger.info("Running scheduled update")
    update_data(SessionLocal())



@asynccontextmanager
async def lifespan(app:FastAPI):
    scheduler = BackgroundScheduler()
    app.state.scheduler = scheduler
    # scheduler.add_job(heartbeat, "interval", minutes=1)
    scheduler.add_job(scheduled_update, "interval", minutes=15)
    scheduler.start()
    yield


app = FastAPI(title="Analytics API", lifespan=lifespan)
# app = FastAPI(title="Analytics API")

origins = os.getenv("CORS_ALLOW_ORIGINS", "").split(",")


# origins = [
#     "http://localhost",
#     "http://localhost:5173",
# ]

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.add_middleware(MetricsMiddleware)
register_freshness_collector()

# @app.on_event('startup')
# def init_data():
#     scheduler = BackgroundScheduler()
#     scheduler.add_job(scheduled_update, 'cron', hour='*')
#     scheduler.add_job(heartbeat, 'cron', minute='*')
#     scheduler.start()

# Routers
app.include_router(subscribers.router, prefix="/api/subscribers", tags=["Subscribers"])
app.include_router(reports.router, prefix="/api/reports", tags=["Digest"])
app.include_router(posts.router, prefix="/api/posts", tags=["Posts"])
app.include_router(updater.router, prefix="/api/updater", tags=["Update"])
app.include_router(tags.router, prefix="/api/tags", tags=["Tags"])

app.mount(MEDIA_URL_PREFIX, StaticFiles(directory=str(MEDIA_PATH)), name="media")


@app.get("/")
def root():
    return {"message": "Analytics API is running"}


@app.get("/metrics")
def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


if __name__ == "__main__":
    uvicorn.run(app,
                host="127.0.0.1",
                port=8001,
                log_config=LOGGING_CONFIG)
