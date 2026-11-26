import os
from dotenv import load_dotenv

load_dotenv()


def _env_bool(name: str, default: str = "false") -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "on")


class Settings:
    DATABASE_URL: str = os.getenv("DATABASE_URL", "sqlite:///./study_room.db")

    JWT_SECRET_KEY: str = os.getenv(
        "JWT_SECRET_KEY", "please-change-this-to-a-random-secret-key-in-production"
    )
    JWT_ALGORITHM: str = os.getenv("JWT_ALGORITHM", "HS256")
    JWT_ACCESS_TOKEN_EXPIRE_MINUTES: int = int(
        os.getenv("JWT_ACCESS_TOKEN_EXPIRE_MINUTES", "15")
    )
    JWT_REFRESH_TOKEN_EXPIRE_DAYS: int = int(
        os.getenv("JWT_REFRESH_TOKEN_EXPIRE_DAYS", "7")
    )
    JWT_ISSUER: str = os.getenv("JWT_ISSUER", "booking-platform")
    JWT_AUDIENCE: str = os.getenv("JWT_AUDIENCE", "booking-web")

    # 令牌撤销列表（refresh 轮换、登出、改密）使用的 Redis；留空则降级为进程内存储
    REDIS_URL: str = os.getenv("REDIS_URL", "")

    # 登录限流：账号维度 5 次/15 分钟，IP 维度 20 次/15 分钟
    LOGIN_MAX_FAILURES: int = int(os.getenv("LOGIN_MAX_FAILURES", "5"))
    LOGIN_LOCK_MINUTES: int = int(os.getenv("LOGIN_LOCK_MINUTES", "15"))
    LOGIN_IP_MAX_FAILURES: int = int(os.getenv("LOGIN_IP_MAX_FAILURES", "20"))
    LOGIN_IP_LOCK_MINUTES: int = int(os.getenv("LOGIN_IP_LOCK_MINUTES", "15"))

    CORS_ORIGINS: str = os.getenv("CORS_ORIGINS", "*")

    DEFAULT_ADMIN_USERNAME: str = os.getenv("DEFAULT_ADMIN_USERNAME", "admin")
    DEFAULT_ADMIN_PASSWORD: str = os.getenv("DEFAULT_ADMIN_PASSWORD", "admin123")

    DEFAULT_MERCHANT_USERNAME: str = os.getenv("DEFAULT_MERCHANT_USERNAME", "merchant")
    DEFAULT_MERCHANT_PASSWORD: str = os.getenv("DEFAULT_MERCHANT_PASSWORD", "merchant123")

    DEEPSEEK_API_KEY: str = os.getenv("DEEPSEEK_API_KEY", "")
    DEEPSEEK_MODEL: str = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")

    # RAG 知识检索：向量由外部 embedding 服务生成，存 knowledge 表的 JSON 字段
    EMBEDDING_API_KEY: str = os.getenv("EMBEDDING_API_KEY", "")
    EMBEDDING_BASE_URL: str = os.getenv(
        "EMBEDDING_BASE_URL", "https://api.siliconflow.cn/v1/embeddings"
    )
    EMBEDDING_MODEL: str = os.getenv("EMBEDDING_MODEL", "BAAI/bge-m3")
    EMBEDDING_DIM: int = int(os.getenv("EMBEDDING_DIM", "1024"))
    EMBEDDING_BATCH_SIZE: int = int(os.getenv("EMBEDDING_BATCH_SIZE", "16"))
    EMBEDDING_TIMEOUT_SECONDS: int = int(os.getenv("EMBEDDING_TIMEOUT_SECONDS", "20"))
    EMBEDDING_MAX_RETRIES: int = int(os.getenv("EMBEDDING_MAX_RETRIES", "2"))

    # LangSmith 追踪：默认关闭；开启后每次对话上报输入/输出/耗时/token/报错
    LANGSMITH_TRACING: bool = _env_bool(
        "LANGSMITH_TRACING", os.getenv("LANGCHAIN_TRACING_V2", "false")
    )
    LANGSMITH_API_KEY: str = os.getenv("LANGSMITH_API_KEY") or os.getenv(
        "LANGCHAIN_API_KEY", ""
    )
    LANGSMITH_PROJECT: str = os.getenv("LANGSMITH_PROJECT") or os.getenv(
        "LANGCHAIN_PROJECT", "booking-agent"
    )
    LANGSMITH_ENDPOINT: str = os.getenv("LANGSMITH_ENDPOINT") or os.getenv(
        "LANGCHAIN_ENDPOINT", ""
    )

    # LLM 调用保护：单请求超时、SDK 重试次数、并发上限、排队等待上限、熔断阈值与冷却
    LLM_TIMEOUT_SECONDS: int = int(os.getenv("LLM_TIMEOUT_SECONDS", "15"))
    LLM_MAX_RETRIES: int = int(os.getenv("LLM_MAX_RETRIES", "1"))
    LLM_MAX_CONCURRENCY: int = int(os.getenv("LLM_MAX_CONCURRENCY", "5"))
    LLM_QUEUE_WAIT_SECONDS: int = int(os.getenv("LLM_QUEUE_WAIT_SECONDS", "10"))
    LLM_CIRCUIT_FAILURE_THRESHOLD: int = int(
        os.getenv("LLM_CIRCUIT_FAILURE_THRESHOLD", "3")
    )
    LLM_CIRCUIT_COOLDOWN_SECONDS: int = int(
        os.getenv("LLM_CIRCUIT_COOLDOWN_SECONDS", "60")
    )

    @property
    def is_sqlite(self) -> bool:
        return self.DATABASE_URL.startswith("sqlite")


settings = Settings()
