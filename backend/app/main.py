import logging
from contextlib import asynccontextmanager
from secrets import token_urlsafe

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import SecretStr
from sqlalchemy import inspect
from starlette.concurrency import run_in_threadpool

from app.api import ai, assets, auth, knowledge
from app.core.config import Settings
from app.core.db import Base, Database
from app.core.errors import failure, install_handlers, success
from app.core.logging import configure_logging
from app.rag.retriever import VectorIndex
from app.services.agent_service import AgentService
from app.services.asset_service import AssetService
from app.services.knowledge_service import KnowledgeService
from app.services.model_service.derain_service import DerainService
from app.services.model_service.device import VisionRuntime
from app.services.model_service.quality_service import QualityService
from app.services.model_service.yolo_service import YoloService
from app.services.storage import Storage

logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None, *, chat_model=None) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        configure_logging()
        state = application.state
        state.db = Database(settings.database_url)
        index = VectorIndex(settings)
        try:
            state.jwt_secret = settings.jwt_secret or SecretStr(token_urlsafe(48))
            if settings.jwt_secret is None:
                logger.warning("Using a temporary JWT secret for this process")
            storage = Storage(settings.data_dir)
            state.assets = AssetService(state.db, storage, settings)
            state.knowledge = KnowledgeService(state.db, storage, settings, index)
            runtime = VisionRuntime(settings)  # 创建一个公共的视觉运行环境
            state.derain = DerainService(state.assets, runtime)  # 创建三个视觉服务
            state.yolo = YoloService(state.assets, runtime)
            state.quality = QualityService(
                state.assets, settings.iqa_cache_dir or settings.data_dir / "torch"
            )
            await run_in_threadpool(state.derain.initialize)  # 初始化 HTMNet 和 YOLO
            await run_in_threadpool(state.yolo.initialize)
            async with AsyncSqliteSaver.from_conn_string(
                str(settings.data_dir / "workflow.sqlite3")
            ) as saver:
                await saver.setup()
                state.agent = AgentService(state, saver, chat_model)  # 创建 Agent
                yield
        finally:
            await run_in_threadpool(index.close)
            await run_in_threadpool(state.db.engine.dispose)

    application = FastAPI(title="Vision-Agent", version="0.1.0", lifespan=lifespan)
    application.state.settings = settings
    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
    )
    install_handlers(application)
    for router in (auth.router, assets.router, knowledge.router, ai.router):
        application.include_router(router, prefix="/api")

    @application.get("/health", tags=["系统"])
    def health():
        return success({"status": "alive", "version": application.version})

    @application.get("/health/ready", tags=["系统"])
    def ready(request: Request):
        state = request.app.state
        try:
            tables = set(inspect(state.db.engine).get_table_names())
        except Exception as exc:
            logger.warning("Database readiness check failed (%s)", type(exc).__name__)
            return failure(503, "DATABASE_UNAVAILABLE", "数据库连接失败")
        if set(Base.metadata.tables).difference(tables):
            return failure(503, "SCHEMA_NOT_READY", "数据库迁移尚未完成")
        if any(
            model.status not in {"disabled", "ready"}
            for model in (state.yolo, state.derain)
        ):
            return failure(503, "MODEL_NOT_READY", "已启用的视觉模型未加载")
        return success(
            {
                "status": "ready",
                "components": {
                    "database": "ready",
                    "derain": state.derain.status,
                    "yolo": state.yolo.status,
                    "llm": (
                        "configured"
                        if settings.llm_api_key and settings.llm_model
                        else "disabled"
                    ),
                },
            }
        )

    return application


app = create_app()
