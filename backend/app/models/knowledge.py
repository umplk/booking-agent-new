from datetime import datetime

from sqlalchemy import Column, DateTime, Integer, String, Text

from app.database import Base


class Knowledge(Base):
    """RAG 知识条目：FAQ 与场景规则卡共用一张表。

    embedding 用 TEXT 存 JSON 数组（B 路径，不引 Chroma/FAISS/numpy）；
    scope=global 的条目不受场景过滤，scope=scenario 的必须带 scenario_id；
    source=platform 的条目所有商家可见，source=merchant 的只对 owner_id 对应商家可见。
    """

    __tablename__ = "knowledge"

    id = Column(Integer, primary_key=True, index=True)
    external_id = Column(String(100), unique=True, nullable=False, index=True)
    type = Column(String(20), nullable=False, default="faq", index=True)
    scope = Column(String(20), nullable=False, default="global", index=True)
    source = Column(String(20), nullable=False, default="platform", index=True)
    owner_id = Column(Integer, nullable=True, index=True)
    scenario_id = Column(Integer, nullable=True, index=True)
    scenario_name = Column(String(100), nullable=True)
    question = Column(String(255), nullable=False)
    content = Column(Text, nullable=False)
    tags = Column(Text, nullable=True)
    embedding = Column(Text, nullable=True)
    dim = Column(Integer, nullable=True)
    content_hash = Column(String(64), nullable=False, index=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)