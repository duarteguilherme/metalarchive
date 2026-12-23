import os

from dotenv import load_dotenv
from pgvector.sqlalchemy import Vector
from sqlalchemy import create_engine, Column, Integer, String, DateTime, BigInteger, ForeignKey, Double, UniqueConstraint
from sqlalchemy.orm import declarative_base, sessionmaker, relationship
from datetime import datetime

# load_dotenv()
#
# DATABASE_URL = os.getenv('DATABASE_URL')
#
# if DATABASE_URL:
#     engine = create_engine(DATABASE_URL)
#     SessionLocal = sessionmaker(bind=engine)
Base = declarative_base()


class BatchRun(Base):
    __tablename__ = "batch_runs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    timestamp = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)

    # Which environment scraped this run. NULL = this environment's own scrape;
    # otherwise the configured name of the peer it was pulled from (docs/sync.md).
    origin = Column(String, nullable=True)
    # The run's id in its origin environment; with `origin` it makes re-pulling idempotent.
    source_run_id = Column(Integer, nullable=True)

    __table_args__ = (UniqueConstraint("origin", "source_run_id", name="uq_batch_runs_origin_source_run"),)

    # relationships
    posts = relationship("PostMetric", back_populates="batch_run")
    subscribers = relationship("Subscriber", back_populates="batch_run")


class Post(Base):
    __tablename__ = "posts"
    id = Column(Integer, primary_key=True)
    text = Column(String)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    # last edit time: conflict resolution and the incremental sync cursor (docs/sync.md)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


# todo: move into Post itself, handle updates
class PostHeader(Base):
    __tablename__ = "posts_header"
    id = Column(Integer, primary_key=True)
    post_id = Column(Integer, ForeignKey("posts.id"), index=True)
    title = Column(String)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
    post = relationship("Post")


class PostTags(Base):
    __tablename__ = "posts_tags"
    id = Column(Integer, primary_key=True)
    post_id = Column(Integer, ForeignKey("posts.id"), index=True)
    name = Column(String)
    probability = Column(Double)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
    post = relationship("Post")


class PostImage(Base):
    __tablename__ = "posts_images"
    id = Column(Integer, primary_key=True)
    post_id = Column(Integer, ForeignKey("posts.id"), index=True)
    file_name = Column(String, nullable=False)
    position = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    post = relationship("Post")


class PostEmbedding(Base):
    __tablename__ = "posts_embeddings"
    id = Column(Integer, primary_key=True)
    post_id = Column(Integer, ForeignKey("posts.id"), index=True, unique=True)
    model_name = Column(String, nullable=False)
    embedding = Column(Vector(384), nullable=False)  # dimension must match aitools/embeddings.py::EMBEDDING_DIMENSIONS
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    post = relationship("Post")


class PostMetric(Base):
    __tablename__ = "posts_metrics"
    id = Column(Integer, primary_key=True, autoincrement=True)
    post_id = Column(Integer, ForeignKey("posts.id"), index=True)
    # todo: remove
    timestamp = Column(DateTime, default=datetime.utcnow, index=True)
    views = Column(Integer, default=0)
    reactions = Column(Integer, default=0)
    comments = Column(Integer, default=0)

    run_id = Column(Integer, ForeignKey("batch_runs.id"), nullable=False, index=True)

    batch_run = relationship("BatchRun", back_populates="posts")
    post = relationship("Post")


class Subscriber(Base):
    __tablename__ = "subscribers"
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, index=True)
    username = Column(String, nullable=True)
    first_name = Column(String, nullable=True)
    last_name = Column(String, nullable=True)
    # todo: remove
    timestamp = Column(DateTime, default=datetime.utcnow, index=True)

    run_id = Column(Integer, ForeignKey("batch_runs.id"), nullable=False, index=True)

    batch_run = relationship("BatchRun", back_populates="subscribers")


# Latest downloaded profile photo per subscriber. photo_id is Telegram's id for
# the photo, so a changed avatar is detected by a differing id and re-downloaded.
class SubscriberPhoto(Base):
    __tablename__ = "subscriber_photos"
    user_id = Column(BigInteger, primary_key=True)
    photo_id = Column(BigInteger, nullable=False)
    file_name = Column(String, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class SubscriberLifecycleStint(Base):
    __tablename__ = "subscriber_lifecycle_stints"
    id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger, index=True)
    username = Column(String, nullable=True)
    first_name = Column(String, nullable=True)
    last_name = Column(String, nullable=True)
    added = Column(DateTime, nullable=False)
    removed = Column(DateTime, nullable=True)
    duration_seconds = Column(Double, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


    # # Create tables
    # Base.metadata.create_all(engine)


class SyncCursor(Base):
    """Incremental-sync progress: for each (peer environment, stream), the newest
    source timestamp already pulled from that peer. Stored on the pulling side."""
    __tablename__ = "sync_cursors"
    peer = Column(String, primary_key=True)
    stream = Column(String, primary_key=True)
    cursor = Column(DateTime, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
