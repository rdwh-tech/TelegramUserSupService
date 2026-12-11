import os
import sys
from urllib.parse import quote

from sqlalchemy.engine import URL

from compose_broker_setup import SLA_USER


def main() -> None:
    """Build the connection URL before starting Alembic or the SLA process."""
    command = sys.argv[1:]
    if not command:
        raise SystemExit("A command is required")
    password = os.environ.get("SLA_DB_PASSWORD")
    if not password:
        raise SystemExit("SLA_DB_PASSWORD must be set")
    os.environ["SLA_DB_DSN"] = URL.create(
        "postgresql",
        username="sla_login",
        password=password,
        host="postgres",
        port=5432,
        database=os.environ["SLA_DB_NAME"],
    ).render_as_string(hide_password=False)
    if "SLA_AMQP_PASSWORD" in os.environ and not os.environ.get("SLA_AMQP_URL"):
        broker_password = os.environ["SLA_AMQP_PASSWORD"]
        if not broker_password:
            raise SystemExit("SLA_AMQP_PASSWORD must be set")
        os.environ["SLA_AMQP_URL"] = (
            f"amqp://{SLA_USER}:{quote(broker_password, safe='')}@rabbitmq:5672/"
        )
    os.execvp(command[0], command)


if __name__ == "__main__":
    main()
