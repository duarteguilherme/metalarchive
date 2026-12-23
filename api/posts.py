from typing import Optional

from fastapi import APIRouter, Depends
from sqlalchemy import update, func, and_
from sqlalchemy.orm import Session, aliased

from db.session import get_db
from storage_client.models import Post, PostMetric, BatchRun, PostTags, PostHeader, PostEmbedding
from storage_client.runs import latest_run
from storage_client.posts import hydrate_posts

router = APIRouter()


@router.get("/post")
def get_post(
    id: int,
    db: Session = Depends(get_db)
):
    post_data = db.query(Post.id.label("post_id"), Post.text).filter(Post.id == id).one()
    post = {"post_id": post_data[0], "text": post_data[1]}
    return hydrate_posts(db, [post])[0]


@router.get("/post_tags")
def get_post_tags(
    post_id: int,
    db: Session = Depends(get_db)
):
    post_tags = db.query(PostTags.id, PostTags.name, PostTags.probability).filter(PostTags.post_id == post_id)
    return convert_data_to_json(post_tags)


@router.get("/post_header")
def get_post_header(
    post_id: int,
    db: Session = Depends(get_db)
):
    header = db.query(PostHeader.title).filter(PostHeader.post_id == post_id).one()[0]
    return header


@router.post("/post_header")
def update_post_header(
    post_id: int,
    title: str,
    db: Session = Depends(get_db)
):
    db.execute(update(PostHeader)
               .where(PostHeader.post_id == post_id)
               .values(title=title))
    db.commit()


@router.get("/posts")
def get_all_posts(
    tag: Optional[str] = None,
    db: Session = Depends(get_db)
):
    latest = latest_run(db)
    latest_run_id = latest.id if latest else None

    pm = aliased(PostMetric)
    query = (
        db.query(Post.id.label("post_id"), Post.text, pm.views, pm.reactions, pm.comments)
        .outerjoin(pm, and_(pm.post_id == Post.id, pm.run_id == latest_run_id))
        .filter(Post.text.isnot(None))
        .order_by(Post.id.desc())
    )
    if tag is not None:
        query = query.join(PostTags, and_(PostTags.post_id == Post.id, PostTags.name == tag))
    return hydrate_posts(db, convert_data_to_json(query))


@router.get("/similar")
def get_similar_posts(
    post_id: int,
    limit: int = 5,
    db: Session = Depends(get_db)
):
    target = db.query(PostEmbedding.embedding).filter(PostEmbedding.post_id == post_id).scalar()
    if target is None:
        return {"available": False, "posts": []}

    other = aliased(PostEmbedding)
    distance = other.embedding.cosine_distance(target).label("distance")
    rows = (
        db.query(Post.id.label("post_id"), Post.text, distance)
        .join(other, other.post_id == Post.id)
        .filter(other.post_id != post_id)
        .order_by(distance)
        .limit(limit)
        .all()
    )

    posts = [
        {"post_id": row.post_id, "text": row.text, "similarity": 1 - row.distance}
        for row in rows
    ]
    return {"available": True, "posts": hydrate_posts(db, posts)}


@router.get("/metrics")
def get_post_metrics(id: int,
    db: Session = Depends(get_db)
):
    pm = aliased(PostMetric)
    br = aliased(BatchRun)
    query = (db.query(br.timestamp,
                    pm.views,
                    pm.reactions,
                    pm.comments
    ).join(
        br, br.id == pm.run_id
    ).filter(pm.post_id == id
    ).order_by(br.timestamp, pm.run_id))

    return convert_data_to_json(query)


def convert_data_to_json(query):
    column_names = list(map(lambda desc: desc['name'], query.column_descriptions))

    def convert_row(row):
        result = {}
        for name, value in zip(column_names, row):
            result[name] = value
        return result

    data = query.all()
    return list(map(convert_row, data))
