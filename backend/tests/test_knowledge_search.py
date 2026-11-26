import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import models  # noqa: F401  注册全部模型
from app.database import Base
from app.models.knowledge import Knowledge
from app.services import knowledge_search as ks
from app.services.embedding import EmbeddingUnavailable

engine = create_engine(
    "sqlite://",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)


@pytest.fixture()
def db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    session = Session()
    yield session
    session.close()


def add(db, external_id, question, vector, *, scope="global", scenario_id=None,
        scenario_name=None, source="platform", owner_id=None):
    db.add(
        Knowledge(
            external_id=external_id,
            type="faq",
            scope=scope,
            source=source,
            owner_id=owner_id,
            scenario_id=scenario_id,
            scenario_name=scenario_name,
            question=question,
            content=f"{question}的答案",
            embedding=json.dumps(vector),
            dim=len(vector),
            content_hash="x",
        )
    )
    db.commit()


def patch_query_vector(monkeypatch, vector):
    monkeypatch.setattr(ks, "embed_texts", lambda texts: [vector for _ in texts])


def test_cosine_ranking_returns_best_match(db, monkeypatch):
    add(db, "g1", "闲聊", [0.0, 1.0, 0.0])
    add(db, "g2", "取消规则", [1.0, 0.0, 0.0])
    add(db, "g3", "预约流程", [0.7, 0.7, 0.0])
    patch_query_vector(monkeypatch, [1.0, 0.0, 0.0])

    hits = ks.search("取消要提前多久", db=db, min_score=0.1)

    assert [h.external_id for h in hits] == ["g2", "g3"]


def test_scenario_scope_is_ignored_without_scenario_id(db, monkeypatch):
    add(db, "global_faq", "通用问题", [1.0, 0.0, 0.0])
    add(db, "rule_1_cancel", "自习室取消", [1.0, 0.0, 0.0],
        scope="scenario", scenario_id=1, scenario_name="自习室")
    patch_query_vector(monkeypatch, [1.0, 0.0, 0.0])

    hits = ks.search("取消规则", db=db, min_score=0.1)

    assert [h.external_id for h in hits] == ["global_faq"]


def test_scenario_filter_prevents_cross_scenario_hits(db, monkeypatch):
    add(db, "rule_1_hours", "自习室开放时间", [1.0, 0.0, 0.0],
        scope="scenario", scenario_id=1, scenario_name="自习室")
    add(db, "rule_3_hours", "羽毛球馆开放时间", [1.0, 0.0, 0.0],
        scope="scenario", scenario_id=3, scenario_name="羽毛球场地")
    patch_query_vector(monkeypatch, [1.0, 0.0, 0.0])

    hits = ks.search("1楼开放时间", scenario_id=1, db=db, min_score=0.1)

    assert [h.external_id for h in hits] == ["rule_1_hours"]
    assert all(h.scenario_id == 1 for h in hits)


def test_merchant_owner_isolation(db, monkeypatch):
    add(db, "platform_faq", "平台通用规则", [1.0, 0.0, 0.0])
    add(db, "merchant_a", "商家A的规则", [1.0, 0.0, 0.0],
        scope="scenario", scenario_id=10, source="merchant", owner_id=1)
    add(db, "merchant_b", "商家B的规则", [1.0, 0.0, 0.0],
        scope="scenario", scenario_id=11, source="merchant", owner_id=2)
    patch_query_vector(monkeypatch, [1.0, 0.0, 0.0])

    hits = ks.search("规则", owner_id=1, scenario_id=10, db=db, min_score=0.1)

    ids = {h.external_id for h in hits}
    assert "platform_faq" in ids
    assert "merchant_a" in ids
    assert "merchant_b" not in ids


def test_low_score_returns_empty(db, monkeypatch):
    add(db, "unrelated", "天气", [0.0, 1.0, 0.0])
    patch_query_vector(monkeypatch, [1.0, 0.0, 0.0])

    assert ks.search("取消规则", db=db, min_score=0.9) == []


def test_embedding_unavailable_degrades_to_empty(db, monkeypatch):
    add(db, "g1", "取消规则", [1.0, 0.0, 0.0])

    def boom(_texts):
        raise EmbeddingUnavailable("no key")

    monkeypatch.setattr(ks, "embed_texts", boom)

    assert ks.search("取消规则", db=db) == []


def test_blank_query_returns_empty(db):
    assert ks.search("   ", db=db) == []