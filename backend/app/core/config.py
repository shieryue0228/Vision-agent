from pathlib import Path

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="VISION_",
        env_file=BACKEND_DIR / ".env",
        extra="ignore",
        env_ignore_empty=True,
    )

    database_url: str = (
        "mysql+pymysql://vision_user@127.0.0.1:3306/vision_agent?charset=utf8mb4"
    )
    jwt_secret: SecretStr | None = None
    jwt_minutes: int = Field(default=120, ge=5, le=1440)
    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]
    data_dir: Path = BACKEND_DIR / "data"
    max_image_bytes: int = 12 * 1024 * 1024
    max_image_pixels: int = 8_000_000
    max_pdf_bytes: int = 24 * 1024 * 1024
    max_pdf_pages: int = 200
    llm_api_key: SecretStr | None = None
    llm_base_url: str | None = None
    llm_model: str = ""
    llm_timeout: float = Field(default=30, gt=0)
    run_timeout: float = Field(default=180, gt=0)
    max_tool_calls: int = Field(default=8, ge=1, le=20)
    max_parallel_tasks: int = Field(default=1, ge=1, le=4)
    max_task_retries: int = Field(default=2, ge=0, le=3)
    max_replans: int = Field(default=1, ge=0, le=3)
    task_retry_delay: float = Field(default=0.15, ge=0, le=5)
    plan_confirmation_tasks: int = Field(default=4, ge=0, le=20)
    review_missing_reference: bool = True
    human_wait_seconds: int = Field(default=86400, ge=60, le=604800)
    max_active_runs: int = Field(default=6, ge=1)
    history_messages: int = Field(default=16, ge=2, le=50)
    yolo_enabled: bool = False
    yolo_weights: str = "yolo11n.pt"
    yolo_confidence: float = Field(default=0.25, gt=0, lt=1)
    yolo_image_size: int = Field(default=640, ge=128, le=2048)
    vision_device: str = Field(default="auto", pattern=r"^(auto|cpu|cuda(?::[0-9]+)?)$")
    cpu_fallback: bool = True
    derain_root: Path | None = None
    derain_weights: Path | None = None
    derain_batch_size: int = Field(default=2, ge=1, le=16)
    iqa_cache_dir: Path | None = None
    embedding_model: str = "BAAI/bge-small-zh-v1.5"
    embedding_device: str = "cpu"
    embedding_local_only: bool = True
    rag_top_k: int = Field(default=5, ge=1, le=12)
    rag_min_score: float = Field(default=0.42, ge=-1, le=1)

    @model_validator(mode="after")
    def validate_configuration(self) -> "Settings":
        if self.jwt_secret and self.jwt_secret.get_secret_value():
            if len(self.jwt_secret.get_secret_value().encode()) < 32:
                raise ValueError("VISION_JWT_SECRET requires at least 32 bytes")
        if bool(self.derain_root) != bool(self.derain_weights):
            raise ValueError("Set both VISION_DERAIN_ROOT and VISION_DERAIN_WEIGHTS")
        return self
