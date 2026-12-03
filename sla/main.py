from asyncio import timeout
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from copy import deepcopy

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from database import analytics_transaction, create_db_engine
from log_format import JsonFormatter


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SLA_")

    host: str = "127.0.0.1"
    port: int = Field(default=8090, ge=1, le=65535)
    db_dsn: SecretStr | None = None
    amqp_url: SecretStr | None = None


def create_app(settings: Settings | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[dict[str, AsyncEngine | None]]:
        db_dsn = (settings if settings is not None else Settings()).db_dsn
        engine = create_db_engine(db_dsn.get_secret_value()) if db_dsn is not None else None
        try:
            yield {"db_engine": engine}
        finally:
            if engine is not None:
                await engine.dispose()

    app = FastAPI(title="Support SLA", lifespan=lifespan)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/ready")
    async def ready(request: Request) -> JSONResponse:
        engine = request.state.db_engine
        if engine is None:
            return JSONResponse({"status": "not_ready"}, status_code=503)

        try:
            async with timeout(2):
                async with analytics_transaction(engine) as connection:
                    await connection.execute(text("SELECT 1"))
        except (SQLAlchemyError, TimeoutError):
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
