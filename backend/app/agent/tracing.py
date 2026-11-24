"""LangSmith 追踪接入。

默认关闭：只有显式开启且配置了 API Key 才上报，避免本地测试与 CI
把数据写进线上项目。意图等动态字段由 annotate_intent 写到节点 run 的
metadata 上，供在 LangSmith 中按 intent / intent_degraded 检索。
"""
import hashlib
import logging
import os

from app.config import settings

logger = logging.getLogger(__name__)


def tracing_enabled() -> bool:
    return bool(settings.LANGSMITH_TRACING and settings.LANGSMITH_API_KEY)


def configure_tracing() -> bool:
    """把配置同步到 LangChain 读取的环境变量，返回最终是否启用。"""
    if not tracing_enabled():
        os.environ["LANGSMITH_TRACING"] = "false"
        os.environ["LANGCHAIN_TRACING_V2"] = "false"
        if settings.LANGSMITH_TRACING and not settings.LANGSMITH_API_KEY:
            logger.warning("LANGSMITH_TRACING 已开启但缺少 LANGSMITH_API_KEY，追踪保持关闭")
        return False

    os.environ["LANGSMITH_TRACING"] = "true"
    os.environ["LANGCHAIN_TRACING_V2"] = "true"
    os.environ["LANGSMITH_API_KEY"] = settings.LANGSMITH_API_KEY
    os.environ["LANGCHAIN_API_KEY"] = settings.LANGSMITH_API_KEY
    os.environ["LANGSMITH_PROJECT"] = settings.LANGSMITH_PROJECT
    os.environ["LANGCHAIN_PROJECT"] = settings.LANGSMITH_PROJECT
    if settings.LANGSMITH_ENDPOINT:
        os.environ["LANGSMITH_ENDPOINT"] = settings.LANGSMITH_ENDPOINT
        os.environ["LANGCHAIN_ENDPOINT"] = settings.LANGSMITH_ENDPOINT
    logger.info("LangSmith 追踪已启用：project=%s", settings.LANGSMITH_PROJECT)
    return True


def user_ref(user_id) -> str:
    """用短哈希代替明文用户 ID：可关联同一用户，又不落原始账号。"""
    raw = "" if user_id is None else str(user_id)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def build_trace_config(session_id: str, user_id, entrypoint: str = "agent.chat") -> dict:
    if not tracing_enabled():
        return {}
    return {
        "run_name": entrypoint,
        "tags": ["booking-agent", entrypoint],
        "metadata": {
            "session_id": session_id,
            "user_ref": user_ref(user_id),
            "entrypoint": entrypoint,
        },
    }


def annotate_intent(intent: str, degraded: bool) -> None:
    """在当前节点 run 上补充意图元数据；未启用或取不到 run 时静默返回。"""
    if not tracing_enabled():
        return
    try:
        from langsmith import get_current_run_tree

        run = get_current_run_tree()
        if run is None:
            return
        engine = "rule" if (degraded or not settings.DEEPSEEK_API_KEY) else "llm"
        run.add_metadata(
            {"intent": intent, "intent_engine": engine, "intent_degraded": bool(degraded)}
        )
        if degraded:
            run.add_tags(["intent-degraded"])
    except Exception:
        logger.debug("LangSmith 意图元数据写入失败", exc_info=True)