"""从数据库生成场景规则卡，并与手写平台 FAQ 合并成知识库 JSONL（第 1 步）。

只读数据库、只写知识文件，不改任何业务代码，也不写知识表。

用法（在 backend/ 目录下运行）：
    python build_knowledge.py                                  # 用默认 DATABASE_URL
    python build_knowledge.py --db-url sqlite:///./eval_rag.db # 用评测库（5 个种子场景）
    python build_knowledge.py --out ../knowledge/knowledge.jsonl

输出字段对齐第 2 步入库：
    id / type / scope / source / owner_id / scenario_id / scenario_name
    / question / content / tags

来源分离：
    - 场景 owner_id 为空 -> source=platform（平台预置）
    - 场景 owner_id 非空 -> source=merchant（商家自建），并保留 owner_id

规则卡只覆盖"能从结构化字段 100% 确认"的规则；资源 attributes 推荐不进知识库
（第 4 步用结构化查询更准，避免向量召回错误结果）。
"""
import argparse
import json
import sys
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.models.resource import Resource
from app.models.scenario import Scenario

KNOWLEDGE_DIR = Path(__file__).resolve().parents[1] / "knowledge"
DEFAULT_FAQ = KNOWLEDGE_DIR / "faq_platform.jsonl"
DEFAULT_OUT = KNOWLEDGE_DIR / "knowledge.jsonl"


def _fmt_minutes(value) -> str:
    if value is None:
        return "未设置"
    minutes = int(value)
    if minutes % 60 == 0 and minutes >= 60:
        return f"{minutes} 分钟（{minutes // 60} 小时）"
    return f"{minutes} 分钟"


def _open_hours(db, scenario_id: int):
    rows = (
        db.query(Resource.open_start, Resource.open_end)
        .filter(Resource.scenario_id == scenario_id, Resource.is_active == True)  # noqa: E712
        .distinct()
        .all()
    )
    return sorted({(start.strftime("%H:%M"), end.strftime("%H:%M")) for start, end in rows})


def build_rule_cards(db, scenario: Scenario) -> list:
    source = "platform" if scenario.owner_id is None else "merchant"
    base = {
        "type": "rule_card",
        "scope": "scenario",
        "source": source,
        "owner_id": scenario.owner_id,
        "scenario_id": scenario.id,
        "scenario_name": scenario.name,
    }
    name = scenario.name
    cards = []

    def add(key: str, question: str, content: str, tags: list):
        cards.append(
            {
                "id": f"rule_{scenario.id}_{key}",
                **base,
                "question": question,
                "content": content,
                "tags": [name, *tags],
            }
        )

    summary_parts = [
        f"场景：{name}",
        f"位置：{scenario.location or '未填写'}",
        f"时间步长：{_fmt_minutes(scenario.time_step_minutes)}",
        f"可约时长：{_fmt_minutes(scenario.min_duration_minutes)} 到 {_fmt_minutes(scenario.max_duration_minutes)}",
        f"最多提前：{scenario.max_advance_days} 天",
        "支持当日预约" if scenario.allow_same_day else "不支持当日预约",
        f"每人最多同时 {scenario.max_active_per_user} 个有效预约",
    ]
    if scenario.min_advance_minutes and scenario.min_advance_minutes > 0:
        summary_parts.append(f"至少提前 {scenario.min_advance_minutes} 分钟预约")
    if scenario.max_minutes_per_day is not None:
        summary_parts.append(f"每人每日最多 {scenario.max_minutes_per_day} 分钟")
    if scenario.cancel_before_minutes is not None:
        summary_parts.append(f"需在开始前 {scenario.cancel_before_minutes} 分钟取消")
    if scenario.booking_notice:
        summary_parts.append(f"注意事项：{scenario.booking_notice}")
    add("summary", f"{name}的预约规则是什么", "\n".join(summary_parts), ["预约规则", "总览"])

    if scenario.cancel_before_minutes is not None:
        minutes = scenario.cancel_before_minutes
        add(
            "cancel",
            f"{name}的取消规则是什么",
            f"{name}需在预约开始前 {minutes} 分钟取消；开始前 {minutes} 分钟内不可取消，系统会拒绝取消请求。",
            ["取消", "规则"],
        )

    add(
        "duration",
        f"{name}的预约时长和每日上限是多少",
        f"{name}单次预约最短 {scenario.min_duration_minutes} 分钟、最长 {scenario.max_duration_minutes} 分钟，"
        f"时间粒度 {scenario.time_step_minutes} 分钟（按步长对齐）。"
        + (
            f"每人每日累计不超过 {scenario.max_minutes_per_day} 分钟。"
            if scenario.max_minutes_per_day is not None
            else "每日累计时长不设上限。"
        ),
        ["时长", "规则"],
    )

    add(
        "advance",
        f"{name}可以提前多久预约",
        f"{name}最多提前 {scenario.max_advance_days} 天预约。"
        + (
            f"还需至少提前 {scenario.min_advance_minutes} 分钟预约。"
            if scenario.min_advance_minutes and scenario.min_advance_minutes > 0
            else "不额外要求提前量。"
        ),
        ["提前预约", "规则"],
    )

    add(
        "quota",
        f"{name}每人最多能约几个",
        f"{name}每个账号同时最多保留 {scenario.max_active_per_user} 个有效预约。",
        ["配额", "规则"],
    )

    if scenario.booking_notice:
        add("notice", f"{name}有什么注意事项", scenario.booking_notice, ["注意事项", "公告"])

    hours = _open_hours(db, scenario.id)
    if hours:
        text = "、".join(f"{start}-{end}" for start, end in hours)
        add("hours", f"{name}的开放时间是什么", f"{name}的资源开放时间为 {text}。", ["开放时间"])

    return cards


def load_faq(path: Path) -> list:
    if not path.exists():
        raise SystemExit(f"找不到 FAQ 文件：{path}")
    items = []
    with path.open(encoding="utf-8") as f:
        for lineno, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                items.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise SystemExit(f"FAQ 第 {lineno} 行不是合法 JSON：{exc}")
    return items


def main():
    parser = argparse.ArgumentParser(description="生成场景规则卡并与 FAQ 合并")
    parser.add_argument("--db-url", default=settings.DATABASE_URL, help="源数据库连接串")
    parser.add_argument("--faq", default=str(DEFAULT_FAQ), help="手写 FAQ JSONL 路径")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="输出知识库 JSONL 路径")
    parser.add_argument("--include-inactive", action="store_true", help="包含已停用场景")
    args = parser.parse_args()

    engine = create_engine(args.db_url)
    Session = sessionmaker(bind=engine)
    db = Session()
    try:
        query = db.query(Scenario)
        if not args.include_inactive:
            query = query.filter(Scenario.is_active == True)  # noqa: E712
        scenarios = query.order_by(Scenario.id).all()
    except Exception as exc:
        raise SystemExit(f"读取场景失败（数据库是否已初始化？）：{exc}")
    finally:
        db.close()

    if not scenarios:
        raise SystemExit(
            "数据库里没有场景。请先初始化数据库（例如 python reset_db.py），"
            "或用 --db-url sqlite:///./eval_rag.db 指定已有数据的库。"
        )

    db = Session()
    try:
        cards = []
        for scenario in scenarios:
            cards.extend(build_rule_cards(db, scenario))
    finally:
        db.close()

    faq = load_faq(Path(args.faq))
    items = faq + cards

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as f:
        for item in items:
            f.write(json.dumps(item, ensure_ascii=False) + "\n")

    by_source = {}
    by_type = {}
    for item in items:
        by_source[item["source"]] = by_source.get(item["source"], 0) + 1
        by_type[item["type"]] = by_type.get(item["type"], 0) + 1

    print(f"场景：{len(scenarios)} 个（平台预置 {sum(1 for s in scenarios if s.owner_id is None)}，"
          f"商家自建 {sum(1 for s in scenarios if s.owner_id is not None)}）")
    print(f"知识条数：{len(items)}（FAQ {len(faq)} + 规则卡 {len(cards)}）")
    print(f"按来源：{by_source}")
    print(f"按类型：{by_type}")
    print(f"已写入：{out_path}")


if __name__ == "__main__":
    main()