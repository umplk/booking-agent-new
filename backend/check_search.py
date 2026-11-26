"""命令行验证知识检索（第 2 步验收 / 第 4 步联调）。

用法（在 backend/ 目录下运行）：
    python check_search.py "自习室取消要提前多久"
    python check_search.py "取消规则" --scenario-id 1 --top-k 5 --min-score 0.3

不传 scenario-id 时只检索全局 FAQ（scope=global）；
传了才把对应场景的规则卡纳入候选，并做 owner 隔离。
"""
import argparse

from app.services.knowledge_search import search


def main():
    parser = argparse.ArgumentParser(description="知识检索验证")
    parser.add_argument("query", help="要检索的问题")
    parser.add_argument("--scenario-id", type=int, default=None, help="限定场景 id，不传只查全局 FAQ")
    parser.add_argument("--owner-id", type=int, default=None, help="当前商家 id，用于商家知识隔离")
    parser.add_argument("--top-k", type=int, default=3)
    parser.add_argument("--min-score", type=float, default=0.35)
    args = parser.parse_args()

    hits = search(
        args.query,
        owner_id=args.owner_id,
        scenario_id=args.scenario_id,
        top_k=args.top_k,
        min_score=args.min_score,
    )
    if not hits:
        print("无命中。常见原因：EMBEDDING_API_KEY 未配置、知识未入库、相似度低于阈值。")
        return

    for hit in hits:
        print(f"{hit.score:.3f}  [{hit.external_id}] {hit.question}")
        print(f"       {hit.content[:120]}")


if __name__ == "__main__":
    main()