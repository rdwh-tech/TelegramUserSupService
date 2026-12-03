from contextlib import AbstractAsyncContextManager

from aio_pika.abc import AbstractRobustConnection


def rabbitmq_connection(amqp_url: str) -> AbstractAsyncContextManager[AbstractRobustConnection]:
    raise NotImplementedError
