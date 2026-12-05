import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from main import Settings, create_app


def test_health_is_available_without_database_settings() -> None:
    with TestClient(create_app(Settings(db_dsn=None))) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readiness_requires_database_settings() -> None:
    with TestClient(create_app(Settings(db_dsn=None))) as client:
        response = client.get("/ready")

    assert response.status_code == 503
    assert response.json() == {"status": "not_ready"}


def test_reads_settings_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SLA_HOST", "127.0.0.1")
    monkeypatch.setenv("SLA_PORT", "8081")
    monkeypatch.setenv("SLA_DB_DSN", "postgresql://sla@localhost/support")
    monkeypatch.setenv("SLA_AMQP_URL", "amqp://analytics@localhost/")

    settings = Settings()

    assert settings.host == "127.0.0.1"
    assert settings.port == 8081
    assert settings.db_dsn is not None
    assert settings.db_dsn.get_secret_value() == "postgresql://sla@localhost/support"
    assert settings.amqp_url is not None
    assert settings.amqp_url.get_secret_value() == "amqp://analytics@localhost/"


def test_invalid_broker_url_fails_application_startup() -> None:
    settings = Settings(db_dsn=None, amqp_url=SecretStr("http://rabbitmq:5672/"))
    with pytest.raises(ValueError, match="RabbitMQ URL"):
        with TestClient(create_app(settings)):
            pytest.fail("the application started with an invalid broker URL")
