# Telegram Based User Support Service

> Система клиентской поддержки через Telegram: бот для клиентов + веб-панель для операторов.

tuss-200??

## SLA в Docker Compose

Скопируйте `.env.example` в `.env`, задайте пароли PostgreSQL, RabbitMQ и SLA,
а затем запустите стек:

```bash
docker compose up --build --wait proxy
```

Nginx принимает запросы на `http://127.0.0.1:8080` по умолчанию.
Маршруты `/api/` обслуживает Go API, а `/analytics/v1/` — SLA.
Для запросов к SLA используйте заголовок `Authorization: Bearer <accessToken>`
с токеном из `POST /api/auth/login`.

Чтобы повторить сквозную проверку, запустите из корня проекта:

```bash
bash deploy/tests/test-sla-compose-e2e.sh
```

Скрипт поднимает отдельный Compose-проект с тестовыми данными, входит через Go API,
создаёт тикет через внутренний API бота и ждёт запись метрик SLA в PostgreSQL.
Затем он запрашивает SLA тикета через Nginx и проверяет `200` с токеном и `401`
без него. По завершении скрипт убирает тестовые контейнеры и тома этого запуска.
