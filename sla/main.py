from asyncio import Task, timeout
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from copy import deepcopy

import uvicorn
from aio_pika.abc import AbstractRobustChannel
from aio_pika.exceptions import AMQPError
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from httpx import AsyncClient
from pydantic import AliasChoices, AnyHttpUrl, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from background_workers import running_sla_workers
from broker import declare_analytics_topology, rabbitmq_connection
from consumer_worker import running_event_consumer
from dashboard_routes import router as dashboard_router
from database import analytics_transaction, create_db_engine
from log_format import JsonFormatter
from dispatch_routes import router as dispatch_router
from operator_routes import router as operator_router
from reconciliation_worker import running_reconciliation
from session_cache import SessionCache
from session_middleware import SessionMiddleware
from ticket_sla_routes import router as ticket_sla_router


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SLA_", validate_by_name=True)

    host: str = "127.0.0.1"
    port: int = Field(default=8090, ge=1, le=65535)
    reconcile_interval_seconds: float = Field(default=600, gt=0, allow_inf_nan=False)
    db_dsn: SecretStr | None = None
    amqp_url: SecretStr | None = None
    background_enabled: bool = False
    events_prefetch: int = Field(default=10, ge=1, le=65535)
    api_base_url: AnyHttpUrl | None = Field(
        default=None, validation_alias=AliasChoices("SLA_API_BASE_URL", "API_BASE_URL"),
    )
    auth_cache_ttl: float = Field(
        default=60, ge=0, le=60, validation_alias=AliasChoices("SLA_AUTH_CACHE_TTL", "AUTH_CACHE_TTL"),
    )

    @field_validator("auth_cache_ttl", mode="before")
    @classmethod
    def parse_auth_cache_ttl(cls, value: object) -> object:
        return value.strip().removesuffix("s") if isinstance(value, str) else value


def create_app(settings: Settings | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(
        _app: FastAPI,
    ) -> AsyncIterator[dict[str, AsyncEngine | AbstractRobustChannel | SessionCache | Task[None] | None]]:
        config = settings if settings is not None else Settings()
        async with AsyncExitStack() as resources:
            engine = None
            if config.db_dsn is not None:
                engine = create_db_engine(config.db_dsn.get_secret_value())
                resources.push_async_callback(engine.dispose)

            broker = None
            broker_channel = None
            if config.amqp_url is not None:
                broker = await resources.enter_async_context(
                    rabbitmq_connection(config.amqp_url.get_secret_value())
                )
                async with timeout(5):
                    broker_channel = await broker.channel()
                    await declare_analytics_topology(broker_channel)

            if config.background_enabled and engine is not None and broker is not None:
                await resources.enter_async_context(running_sla_workers(engine, broker))
                await resources.enter_async_context(
                    running_reconciliation(engine, interval_seconds=config.reconcile_interval_seconds)
                )

            session_cache = None
            if config.api_base_url is not None:
                http_client = await resources.enter_async_context(
                    AsyncClient(base_url=str(config.api_base_url), trust_env=False),
                )
                session_cache = SessionCache(http_client, ttl_seconds=config.auth_cache_ttl)

            consumer = None
            if engine is not None and broker is not None:
                consumer = await resources.enter_async_context(
                    running_event_consumer(engine, broker, prefetch_count=config.events_prefetch)
                )

            yield {
                "db_engine": engine,
                "broker_channel": broker_channel,
                "event_consumer": consumer,
                "session_cache": session_cache,
            }

    app = FastAPI(title="Support SLA", lifespan=lifespan)
    app.add_middleware(SessionMiddleware)
    app.include_router(dashboard_router)
    app.include_router(operator_router)
    app.include_router(dispatch_router)
    app.include_router(ticket_sla_router)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/ready")
    async def ready(request: Request) -> JSONResponse:
        engine = request.state.db_engine
        broker_channel = request.state.broker_channel
        consumer = request.state.event_consumer
        if (
            engine is None or broker_channel is None or broker_channel.is_closed
            or consumer is None or consumer.done()
        ):
            return JSONResponse({"status": "not_ready"}, status_code=503)

        try:
            async with timeout(2):
                await broker_channel.ready()
                async with analytics_transaction(engine) as connection:
                    await connection.execute(text("SELECT 1"))
        except (AMQPError, SQLAlchemyError, TimeoutError):
            return JSONResponse({"status": "not_ready"}, status_code=503)

        return JSONResponse({"status": "ok"})

    return app


app = create_app()


def main() -> None:
    settings = Settings()
    log_config = deepcopy(uvicorn.config.LOGGING_CONFIG)
    log_config["formatters"] = {
        name: {"()": JsonFormatter} for name in log_config["formatters"]
    }
    uvicorn.run(
        app,
        host=settings.host,
        port=settings.port,
        log_config=log_config,
        timeout_graceful_shutdown=10,
    )


if __name__ == "__main__":
    main()
