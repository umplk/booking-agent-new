"""知识检索：向量余弦 + 来源/场景双重过滤。

过滤规则（与第 1 步验证出的"跨场景串扰"问题对应）：
    - scope=global 的条目任何查询都可见；
    - scope=scenario 的条目只有指定 scenario_id 一致时才可见，避免"1楼"
      这类词把别家场景的规则召回；
    - source=platform / owner_id 为空的条目所有商家可见；
    - source=merchant 的条目只对 owner_id 一致的商家可见，防止串店。

embedding 不可用时返回空列表，由上层决定拒答或走规则兜底，不抛异常。
"""
import json
import logging
from dataclasses import dataclass
from typing import Optional

from sqlalchemy import or_

from app.database import SessionLocal
from app.models.knowledge import Knowledge
from app.services.embedding import EmbeddingError, cosine, embed_texts

logger = logging.getLogger(__name__)


@dataclass
class KnowledgeHit:
    external_id: str
    question: str
    content: str
    score: float
    scenario_id: Optional[int]
    scenario_name: Optional[str]
    source: str
    owner_id: Optional[int]


def _eligible(scenario_id: Optional[int], owner_id: Optional[int]):
    if scenario_id is not None:
        scope_clause = or_(
            Knowledge.scope == "global",
            Knowledge.scenario_id == scenario_id,
        )
    else:
        scope_clause = Knowledge.scope == "global"

    if owner_id is not None:
        owner_clause = or_(
            Knowledge.source == "platform",
            Knowledge.owner_id.is_(None),
            Knowledge.owner_id == owner_id,
        )
    else:
        owner_clause = Knowledge.source == "platform"

    return scope_clause, owner_clause


def search(
    query: str,
    *,
    owner_id: Optional[int] = None,
    scenario_id: Optional[int] = None,
    top_k: int = 3,
    min_score: float = 0.35,
    db=None,
) -> list:
    query = (query or "").strip()
    if not query:
        return []

    try:
        query_vector = embed_texts([query])[0]
    except EmbeddingError as exc:
        logger.warning("知识检索跳过（embedding 不可用）：%s", exc)
        return []

    own_session = db is None
    session = db or SessionLocal()
    try:
        scope_clause, owner_clause = _eligible(scenario_id, owner_id)
        rows = session.query(Knowledge).filter(scope_clause, owner_clause).all()

        scored = []
        for row in rows:
            if not row.embedding:
                continue
            try:
                vector = json.loads(row.embedding)
            except (TypeError, ValueError):
                continue
            score = cosine(query_vector, vector)
            if score < min_score:
                continue
            scored.append(
                (
                    score,
                    KnowledgeHit(
                        external_id=row.external_id,
                        question=row.question,
                        content=row.content,
                        score=score,
                        scenario_id=row.scenario_id,
                        scenario_name=row.scenario_name,
                        source=row.source,
                        owner_id=row.owner_id,
                    ),
                )
            )

        scored.sort(key=lambda item: item[0], reverse=True)
        return [hit for _, hit in scored[:top_k]]
    finally:
        if own_session:
            session.close()