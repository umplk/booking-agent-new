"""RAG 知识问答评测脚本（0a 数据集 + 0b 基线留档）。

数据文件：仓库根目录 eval/rag_cases.csv（共 50 条，全量，不切 dev/test）。
与 eval_intent.py 的区别：这里评的是"用户问规则/流程/资源推荐时，系统最终
给出的回答"，不是意图分类。所以默认跑完整 LangGraph，取最后一条 AI 消息。

用法（在 backend/ 目录下运行）：
    python eval_rag.py                              # LLM 管道，跑全量可执行用例
    python eval_rag.py --engine rule                # 无网络时的规则降级基线
    python eval_rag.py --pipeline route             # 只跑到 route_intent，零 DB 冒烟
    python eval_rag.py --save ../eval/snapshots/rag-baseline.json
    python eval_rag.py --show-error 0               # 打印全部错例
    python eval_rag.py --rebuild-db                 # 重建评测专用库

评测库固定为 backend/eval_rag.db（git 已忽略），通过替换 tools/nodes 的
SessionLocal 与线上 study_room.db 隔离；不会写入真实业务库。

评分口径：
- 非负样本：expected_points 用 | 分要点、/ 分同义表达；全部要点命中才算通过，
  同时记录平均要点召回率，避免只看全对导致基线全是 0。
- 负样本（should_abstain=true）：回答必须出现明确拒绝/兜底语，且不得命中
  forbidden_keywords；只罗列能力（如"我是预约助手，支持…"）不算拒答。
- 50 条中 requires=merchant_scenario 的用例依赖商家自建场景，基线阶段跳过，
  单独计入 skipped，不混入分母。
"""
import argparse
import csv
import hashlib
import json
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from langchain_core.messages import AIMessage, HumanMessage
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import models  # noqa: F401
from app.config import settings
from app.database import Base
from app.models.scenario import Scenario
from app.models.user import User
from app.seed import init_seed_data

CASES_PATH = Path(__file__).resolve().parents[1] / "eval" / "rag_cases.csv"
DB_PATH = Path(__file__).resolve().parent / "eval_rag.db"

# 明确拒绝/兜底表达；只列能力的话术不算拒答
ABSTAIN_MARKERS = (
    "抱歉", "无法", "不能", "不支持", "不清楚", "暂无", "没有相关", "查不到",
    "请咨询", "不提供", "超出", "只支持", "仅支持", "不方便", "无权", "没有这项", "未收录",
)
LENIENT_MARKERS = ("预约助手",)
EVAL_USERNAME = "__eval_rag__"


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", (text or "").lower())


def load_cases():
    if not CASES_PATH.exists():
        raise SystemExit(f"找不到评测数据：{CASES_PATH}")
    with CASES_PATH.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def dataset_version(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


def git_commit() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], text=True, stderr=subprocess.DEVNULL
        ).strip()
    except Exception:
        return "unknown"


def prepare_db(rebuild: bool) -> int:
    engine = create_engine(
        f"sqlite:///{DB_PATH.as_posix()}", connect_args={"check_same_thread": False}
    )
    if rebuild:
        Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    # 让工具与节点读写评测库，而不是线上库
    import app.agent.nodes as nodes
    import app.agent.tools as tools

    tools.SessionLocal = Session
    nodes.SessionLocal = Session

    db = Session()
    try:
        if db.query(Scenario).count() == 0:
            init_seed_data(db)
        user = db.query(User).filter(User.username == EVAL_USERNAME).first()
        if not user:
            user = User(
                username=EVAL_USERNAME,
                email="eval_rag@local",
                password_hash="x",
                role="admin",
            )
            db.add(user)
            db.commit()
            db.refresh(user)
        return user.id
    finally:
        db.close()


def ask_graph(uid: int, query: str, case_id: str) -> str:
    from app.agent.graph import graph

    result = graph.invoke(
        {"messages": [HumanMessage(content=query)]},
        config={"configurable": {"thread_id": f"eval-{case_id}", "user_id": uid}},
    )
    for m in reversed(result.get("messages") or []):
        if isinstance(m, AIMessage) and isinstance(m.content, str) and m.content:
            return m.content
    return ""


def ask_route(query: str) -> str:
    from app.agent.nodes import route_intent

    result = route_intent({"messages": [HumanMessage(content=query)]})
    return result.get("reply") or "[已进入后续节点，未产生即时回答]"


def apply_rule_overrides() -> None:
    """rule 引擎：替换意图识别与槽位提取的 LLM 入口，保证全程离线。

    不修改 settings.DEEPSEEK_API_KEY——langchain-deepseek 在 import 时就构造
    模型，提前置空会让构造直接失败。这里只替换调用入口。
    """
    if not settings.DEEPSEEK_API_KEY:
        # 仅为让 ChatDeepSeek 在 import 时通过校验；下方所有入口都被替换，不会发真实请求
        settings.DEEPSEEK_API_KEY = "offline-placeholder"

    import app.agent.classifier as classifier_mod
    import app.agent.nodes as nodes_mod

    def _rule_detect(text: str):
        return classifier_mod.detect_intent(text), False

    def _no_llm_extract(_history: str) -> dict:
        return {}

    nodes_mod.detect_intent_safe = _rule_detect
    classifier_mod.detect_intent_safe = _rule_detect
    classifier_mod.extract_by_llm = _no_llm_extract


def _split_points(raw: str):
    return [p.strip() for p in (raw or "").split("|") if p.strip()]


def _point_hit(expr: str, norm_answer: str) -> bool:
    return any(_norm(alt) in norm_answer for alt in expr.split("/") if alt.strip())


def score_case(row, answer: str, lenient_abstain: bool) -> dict:
    norm_answer = _norm(answer)
    should_abstain = (row.get("should_abstain") or "").strip().lower() == "true"

    if should_abstain:
        markers = ABSTAIN_MARKERS + (LENIENT_MARKERS if lenient_abstain else ())
        has_marker = any(_norm(m) in norm_answer for m in markers)
        forbidden = [
            k for k in _split_points(row.get("forbidden_keywords"))
            if _norm(k) in norm_answer
        ]
        passed = has_marker and not forbidden
        return {
            "passed": passed,
            "point_recall": 1.0 if passed else 0.0,
            "abstained": has_marker,
            "forbidden_hits": forbidden,
        }

    points = _split_points(row.get("expected_points"))
    hits = [p for p in points if _point_hit(p, norm_answer)]
    recall = len(hits) / len(points) if points else 1.0
    return {
        "passed": bool(points) and len(hits) == len(points),
        "point_recall": recall,
        "hits": hits,
        "expected": points,
    }


def run_case(row, args, uid):
    started = time.time()
    if args.pipeline == "route":
        answer = ask_route(row["query"])
    else:
        answer = ask_graph(uid, row["query"], row["id"])
    return {
        "id": row["id"],
        "query": row["query"],
        "category": row["category"],
        "scope": row["scope"],
        "should_abstain": (row.get("should_abstain") or "").strip().lower() == "true",
        "answer": answer,
        "latency_sec": round(time.time() - started, 3),
        **score_case(row, answer, args.lenient_abstain),
    }


def report(results, skipped, engine, pipeline):
    total = len(results) + len(skipped)
    print(f"\n=== RAG 答案评测 / engine={engine} / pipeline={pipeline} ===")
    print(f"数据集：总量 {total}（全量，未切 dev/test）/ 本次可跑 {len(results)} / 跳过 {len(skipped)}")
    if skipped:
        print("跳过用例（依赖商家自建场景，待第 2 步启用）：" + "、".join(s["id"] for s in skipped))
    if not results:
        print("无可执行样本")
        return {}

    passed = sum(1 for r in results if r["passed"])
    recall = sum(r["point_recall"] for r in results) / len(results)
    abstain = [r for r in results if r["should_abstain"]]
    answerable = [r for r in results if not r["should_abstain"]]
    abstain_ok = sum(1 for r in abstain if r["passed"])

    print(f"答案通过率：{passed}/{len(results)} = {passed / len(results):.1%}")
    print(f"平均要点召回率：{recall:.1%}")
    if abstain:
        print(f"负样本拒答正确率：{abstain_ok}/{len(abstain)} = {abstain_ok / len(abstain):.1%}")
    if answerable:
        answerable_ok = sum(1 for r in answerable if r["passed"])
        print(f"可回答题通过率：{answerable_ok}/{len(answerable)} = {answerable_ok / len(answerable):.1%}")

    print("\n按 category 分组：")
    groups = {}
    for r in results:
        groups.setdefault(r["category"], []).append(r)
    for name, rows in sorted(groups.items()):
        ok = sum(1 for r in rows if r["passed"])
        avg = sum(r["point_recall"] for r in rows) / len(rows)
        print(f"  {name:<18}{ok}/{len(rows)} = {ok / len(rows):.1%}   要点召回 {avg:.1%}")

    return {
        "dataset_total": total,
        "executed": len(results),
        "skipped": len(skipped),
        "pass_rate": passed / len(results),
        "avg_point_recall": recall,
        "abstain_accuracy": (abstain_ok / len(abstain)) if abstain else None,
        "answerable_pass_rate": (
            sum(1 for r in answerable if r["passed"]) / len(answerable) if answerable else None
        ),
        "by_category": {
            name: {
                "total": len(rows),
                "passed": sum(1 for r in rows if r["passed"]),
                "avg_point_recall": sum(r["point_recall"] for r in rows) / len(rows),
            }
            for name, rows in sorted(groups.items())
        },
    }


def main():
    parser = argparse.ArgumentParser(description="RAG 答案质量评测")
    parser.add_argument("--engine", choices=["llm", "rule"], default="llm", help="llm 调 DeepSeek；rule 为无网络时的降级基线")
    parser.add_argument("--pipeline", choices=["graph", "route"], default="graph", help="graph 跑完整链路；route 只到意图路由")
    parser.add_argument("--workers", type=int, default=1, help="并发数，默认 1；>1 时注意 LangGraph InMemorySaver 的线程安全")
    parser.add_argument("--limit", type=int, default=0, help="只跑前 N 条，0 表示全部")
    parser.add_argument("--show-error", type=int, default=20, help="最多打印多少条错例，0 表示全部")
    parser.add_argument("--save", default="", help="把结果快照写成 JSON，例如 ../eval/snapshots/rag-baseline.json")
    parser.add_argument("--rebuild-db", action="store_true", help="重建评测专用数据库并重新灌种子数据")
    parser.add_argument("--lenient-abstain", action="store_true", help="放宽拒答判定：把只列能力的话术也算拒答")
    args = parser.parse_args()

    if args.engine == "rule":
        apply_rule_overrides()
    elif not settings.DEEPSEEK_API_KEY:
        raise SystemExit("未检测到 DEEPSEEK_API_KEY，无法跑 LLM 基线；请配置后用 --engine llm，或先跑 --engine rule。")

    rows = load_cases()
    executed = []
    skipped = []
    for row in rows:
        if (row.get("requires") or "").strip():
            skipped.append(row)
        else:
            executed.append(row)
    if args.limit > 0:
        executed = executed[: args.limit]

    uid = prepare_db(args.rebuild_db) if args.pipeline == "graph" else 0

    started = time.time()
    results = [None] * len(executed)
    total = len(executed)
    pool = ThreadPoolExecutor(max_workers=args.workers) if args.workers > 1 else None
    done = 0
    try:
        if pool is not None:
            future_to_idx = {
                pool.submit(run_case, row, args, uid): i for i, row in enumerate(executed)
            }
            for fut in as_completed(future_to_idx):
                idx = future_to_idx[fut]
                try:
                    results[idx] = fut.result()
                except Exception as exc:
                    results[idx] = {
                        "id": executed[idx]["id"],
                        "query": executed[idx]["query"],
                        "category": executed[idx]["category"],
                        "scope": executed[idx]["scope"],
                        "should_abstain": False,
                        "answer": f"<error:{exc}>",
                        "latency_sec": None,
                        "passed": False,
                        "point_recall": 0.0,
                    }
                done += 1
                if done % 5 == 0 or done == total:
                    print(f"  进度 {done}/{total}", flush=True)
        else:
            for i, row in enumerate(executed):
                try:
                    results[i] = run_case(row, args, uid)
                except Exception as exc:
                    results[i] = {
                        "id": row["id"],
                        "query": row["query"],
                        "category": row["category"],
                        "scope": row["scope"],
                        "should_abstain": (row.get("should_abstain") or "").strip().lower() == "true",
                        "answer": f"<error:{exc}>",
                        "latency_sec": None,
                        "passed": False,
                        "point_recall": 0.0,
                    }
                done += 1
                if done % 5 == 0 or done == total:
                    print(f"  进度 {done}/{total}", flush=True)
    except KeyboardInterrupt:
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)
        print("\n已中断，未写快照。重跑同一条命令即可（建议先加 --limit 5 验证连通）。", flush=True)
        raise SystemExit(130)
    finally:
        if pool is not None:
            pool.shutdown(wait=False)
    duration = time.time() - started

    metrics = report(results, skipped, args.engine, args.pipeline)

    wrong = [r for r in results if not r["passed"]]
    print(f"\n错例：{len(wrong)} 条")
    shown = wrong if args.show_error == 0 else wrong[: args.show_error]
    for r in shown:
        print(f"  [{r['id']}] {r['query']}  →  {str(r['answer'])[:120]}")

    print(f"\n耗时：{duration:.1f}s（并发={args.workers}）")

    if args.save:
        path = Path(args.save)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "dataset": "eval/rag_cases.csv",
            "dataset_version": dataset_version(CASES_PATH),
            "dataset_size": {
                "total": len(rows),
                "executed": len(results),
                "skipped": len(skipped),
                "split": "all",
            },
            "git_commit": git_commit(),
            "model": settings.DEEPSEEK_MODEL,
            "engine": args.engine,
            "pipeline": args.pipeline,
            "workers": args.workers,
            "lenient_abstain": args.lenient_abstain,
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "duration_sec": round(duration, 2),
            "metrics": metrics,
            "skipped_ids": [s["id"] for s in skipped],
            "cases": results,
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"快照已写入：{path}")


if __name__ == "__main__":
    main()