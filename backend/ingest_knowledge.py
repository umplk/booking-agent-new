"""把 knowledge.jsonl 入库到 knowledge 表，并计算向量（第 2 步）。

用法（在 backend/ 目录下运行）：
    python ingest_knowledge.py --dry-run                       # 只统计，不发请求、不写库
    python ingest_knowledge.py                                 # 真实调用硅基流动，增量入库
    python ingest_knowledge.py --rebuild                       # 清空后全量重建
    python ingest_knowledge.py --db-url sqlite:///./eval_rag.db
    python ingest_knowledge.py --fake-embedding                # 仅验证流程，向量不可用于真实检索

增量判断：external_id 已存在且 content_hash 一致则跳过；内容变化则重新算向量并更新。
--prune 会删除 JSONL 中已不存在的旧条目。
"""
import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.models.knowledge import Knowledge
from app.services.embedding import EmbeddingError, embed_texts, fake_embed_texts

KNOWLEDGE_PATH = Path(__file__).resolve().parents[1] / "knowledge" / "knowledge.jsonl"


def load_items(path: Path) -> list:
    if not path.exists():
        raise SystemExit(
            f"找不到知识文件：{path}\n"
            "请先运行 python build_knowledge.py 生成，或检查 --file 参数。"
        )
    items = []
    with path.open(encoding="utf-8") as f:
        for lineno, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError as exc:
                raise SystemExit(f"第 {lineno} 行不是合法 JSON：{exc}")
            for field in ("id", "question", "content", "scope", "source"):
                if not item.get(field):
                    raise SystemExit(f"第 {lineno} 行缺少必填字段 {field}")
            items.append(item)
    ids = [item["id"] for item in items]
    if len(ids) != len(set(ids)):
        raise SystemExit("知识文件里存在重复 id，请先修正再入库")
    return items


def content_hash(item: dict) -> str:
    raw = f"{item['question']}\n{item['content']}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def main():
    parser = argparse.ArgumentParser(description="知识入库与向量计算")
    parser.add_argument("--file", default=str(KNOWLEDGE_PATH), help="知识 JSONL 路径")
    parser.add_argument("--db-url", default=settings.DATABASE_URL, help="目标数据库连接串")
    parser.add_argument("--dry-run", action="store_true", help="只统计新增/更新/跳过，不发请求、不写库")
    parser.add_argument("--rebuild", action="store_true", help="先清空 knowledge 表再全量入库")
    parser.add_argument("--prune", action="store_true", help="删除 JSONL 中已不存在的旧条目")
    parser.add_argument("--fake-embedding", action="store_true", help="用占位向量验证流程，真实检索前必须用真实 key 重跑 --rebuild")
    parser.add_argument("--limit", type=int, default=0, help="只处理前 N 条，0 表示全部")
    args = parser.parse_args()

    if args.dry_run and args.fake_embedding:
        raise SystemExit("--dry-run 与 --fake-embedding 不能同时使用")
    if args.fake_embedding:
        print("警告：当前使用占位向量，入库结果不能用于真实语义检索；验证完请用真实 key 重跑 --rebuild。")

    items = load_items(Path(args.file))
    if args.limit > 0:
        items = items[: args.limit]

    engine = create_engine(args.db_url)
    from app.database import Base
    from app import models  # noqa: F401  确保 knowledge 表被注册

    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    db = Session()

    try:
        if args.rebuild:
            deleted = db.query(Knowledge).delete()
            db.commit()
            print(f"已清空 knowledge 表：{deleted} 条")

        existing = {row.external_id: row for row in db.query(Knowledge).all()}
        pending = []
        skipped = 0
        for item in items:
            digest = content_hash(item)
            old = existing.get(item["id"])
            if old and old.content_hash == digest and old.embedding:
                skipped += 1
                continue
            pending.append((item, digest))

        print(f"知识文件：{len(items)} 条 / 已存在且未变化：{skipped} 条 / 待处理：{len(pending)} 条")

        if args.dry_run:
            for item, digest in pending:
                action = "更新" if item["id"] in existing else "新增"
                print(f"  [{action}] {item['id']}")
            print("dry-run 结束，未发请求、未写库。")
            return

        if pending and not args.fake_embedding and not settings.EMBEDDING_API_KEY:
            raise SystemExit(
                "未配置 EMBEDDING_API_KEY，无法真实入库。\n"
                "请在 backend/.env 增加 EMBEDDING_API_KEY=sk-... 后重跑；"
                "只想先验证流程可加 --fake-embedding。"
            )

        started = time.time()
        added = 0
        updated = 0
        try:
            batch_texts = [f"{item['question']}\n{item['content']}" for item, _ in pending]
            vectors = (
                fake_embed_texts(batch_texts)
                if args.fake_embedding
                else embed_texts(batch_texts)
            )
            for idx, ((item, digest), vector) in enumerate(zip(pending, vectors), 1):
                old = existing.get(item["id"])
                if old is None:
                    old = Knowledge(external_id=item["id"])
                    db.add(old)
                    added += 1
                else:
                    updated += 1
                old.type = item.get("type") or "faq"
                old.scope = item.get("scope") or "global"
                old.source = item.get("source") or "platform"
                old.owner_id = item.get("owner_id")
                old.scenario_id = item.get("scenario_id")
                old.scenario_name = item.get("scenario_name")
                old.question = item["question"]
                old.content = item["content"]
                old.tags = json.dumps(item.get("tags") or [], ensure_ascii=False)
                old.embedding = json.dumps(vector)
                old.dim = len(vector)
                old.content_hash = digest
                if idx % 10 == 0 or idx == len(pending):
                    print(f"  入库进度 {idx}/{len(pending)}", flush=True)
            db.commit()
        except KeyboardInterrupt:
            db.rollback()
            print("\n已中断，本次未提交。重跑同一条命令即可。", flush=True)
            raise SystemExit(130)
        except EmbeddingError as exc:
            db.rollback()
            raise SystemExit(f"向量计算失败，已回滚：{exc}")

        pruned = 0
        if args.prune:
            keep = {item["id"] for item in items}
            stale = [row for row in db.query(Knowledge).all() if row.external_id not in keep]
            for row in stale:
                db.delete(row)
            db.commit()
            pruned = len(stale)

        duration = time.time() - started
        print(
            f"完成：新增 {added} / 更新 {updated} / 跳过 {skipped}"
            + (f" / 清理 {pruned}" if args.prune else "")
            + f"，耗时 {duration:.1f}s"
        )
    finally:
        db.close()


if __name__ == "__main__":
    main()