import json
import os
from base64 import b64encode
from re import escape
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from broker import (
    ANALYTICS_DLQ,
    ANALYTICS_QUEUE,
    ANALYTICS_RETRY_QUEUE,
    DEAD_LETTER_EXCHANGE,
    EVENTS_EXCHANGE,
)


SLA_USER = "analytics"
MANAGEMENT_API = "http://rabbitmq:15672/api"


def main() -> None:
    """Provision the dedicated SLA user in the Compose broker."""
    if os.environ.get("SLA_AMQP_URL"):
        return
    password = os.environ.get("SLA_AMQP_PASSWORD")
    if not password:
        raise SystemExit("SLA_AMQP_PASSWORD must be set")
    admin = os.environ["RABBITMQ_USER"]
    if admin == SLA_USER:
        raise SystemExit("RABBITMQ_USER must differ from the SLA user (analytics)")
    credentials = f"{admin}:{os.environ['RABBITMQ_PASSWORD']}".encode()
    headers = {
        "Authorization": "Basic " + b64encode(credentials).decode("ascii"),
        "Content-Type": "application/json",
    }

    # The Erlang node can be healthy before its management listener is ready.
    request = Request(f"{MANAGEMENT_API}/whoami", headers=headers)
    for attempt in range(10):
        try:
            with urlopen(request, timeout=3):
                break
        except (URLError, TimeoutError) as error:
            if isinstance(error, HTTPError) and error.code < 500:
                raise SystemExit(
                    f"RabbitMQ management authentication failed: HTTP {error.code}"
                ) from None
            if attempt == 9:
                raise SystemExit("RabbitMQ management API is unavailable") from None
            sleep(1)

    vhost = quote("/", safe="")
    bindable_resources = (
        EVENTS_EXCHANGE,
        DEAD_LETTER_EXCHANGE,
        ANALYTICS_QUEUE,
        ANALYTICS_RETRY_QUEUE,
    )
    topology = "^(" + "|".join(map(escape, (*bindable_resources, ANALYTICS_DLQ))) + ")$"
    # The retry queue and final dead-letter publish use the default exchange.
    writable = "^(" + "|".join(map(escape, (*bindable_resources, "amq.default"))) + ")$"
    definitions = (
        (f"users/{SLA_USER}", {"password": password, "tags": ""}),
        (
            f"topic-permissions/{vhost}/{SLA_USER}",
            {
                "exchange": EVENTS_EXCHANGE,
                "write": r"^api\.sla\..+$",
                "read": r"^analytics\.#$",
            },
        ),
        (
            f"permissions/{vhost}/{SLA_USER}",
            {"configure": topology, "write": writable, "read": topology},
        ),
    )
    for path, body in definitions:
        request = Request(
            f"{MANAGEMENT_API}/{path}",
            data=json.dumps(body).encode(),
            headers=headers,
            method="PUT",
        )
        try:
            with urlopen(request, timeout=5):
                pass
        except HTTPError as error:
            raise SystemExit(
                f"RabbitMQ management request {path} failed: HTTP {error.code}"
            ) from None
        except (URLError, TimeoutError):
            raise SystemExit(f"RabbitMQ management request {path} could not connect") from None


if __name__ == "__main__":
    main()
