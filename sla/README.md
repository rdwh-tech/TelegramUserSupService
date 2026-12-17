# SLA-сервис

## Запуск и проверка

В корне репозитория скопируйте настройки из `.env.example` в `.env` и задайте собственные значения, в том числе непустые `SLA_DB_PASSWORD` и `SLA_AMQP_PASSWORD` для отдельных учётных записей SLA в PostgreSQL и RabbitMQ:

```bash
cp .env.example .env
# Отредактируйте .env, включая SLA_DB_PASSWORD и SLA_AMQP_PASSWORD.
docker compose up --build --wait proxy
```

Compose запускает миграции и необходимые зависимости. Проверить готовность именно SLA можно из контейнера `sla`:

```bash
docker compose exec -T sla python -c "from urllib.request import urlopen; print(urlopen('http://127.0.0.1:8090/ready').read().decode())"
# {"status":"ok"}
```

Публичный `/ready` через Nginx относится к Go API, а не к SLA. Публичный порт по умолчанию — `8080`. Для запросов к аналитике войдите через Go API, используя существующую учётную запись с компанией, и возьмите поле `accessToken` ответа:

```bash
curl -sS -X POST http://localhost:8080/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"login":"<login>","password":"<password>"}'
# {"accessToken":"...", ...}
export TOKEN='<accessToken>'
```

Сквозная проверка в отдельном Compose-проекте:

```bash
bash deploy/tests/test-sla-compose-e2e.sh
```

Она создаёт тикет через Go API, проверяет сохранение его SLA-метрик в PostgreSQL **до** вызова B6 и затем проверяет через Nginx ответ `200` с настоящим токеном и `401` без токена. Скрипт создаёт и удаляет собственные контейнеры и тома.

## API B1–B7

Все пути начинаются с `http://localhost:8080/analytics/v1`; передавайте `Authorization: Bearer $TOKEN`. B1–B5 доступны роли `admin`, B6–B7 также ролям `operator_l1` и `operator_l2`. Компания берётся из проверенной сессии. При отсутствии действительной сессии возвращается `401 UNAUTHORIZED`, при недостаточной роли — `403 ACCESS_DENIED`.

Для B1–B5 обязательны параметры `from` и `to`: дата и время ISO 8601 с часовым поясом, например `2026-12-08T09:00:00Z`; `to` не раньше `from`. По умолчанию период ограничен 366 днями. B1–B3 дополнительно принимают необязательные `status` (`new`, `in_progress`, `waiting_client`, `closed`) и `operator_id` (UUID). Примеры ниже используют:

```bash
BASE=http://localhost:8080/analytics/v1
FROM=2026-12-08T09:00:00Z
TO=2026-12-08T12:00:00Z
OPERATOR=00000000-0000-0000-0000-000000000836
TICKET=00000000-0000-0000-0000-00000000189d
```

### B1 — обзор

`GET /overview`, роль `admin`. Кроме общих фильтров принимает `granularity`: `day` (по умолчанию), `week` или `month`, для расчёта динамики.

```bash
curl -sS -G "$BASE/overview" -H "Authorization: Bearer $TOKEN" \
  --data-urlencode "from=$FROM" --data-urlencode "to=$TO"
```

Пример ответа для периода без тикетов:

```json
{"period":{"from":"2026-12-08T09:00:00Z","to":"2026-12-08T12:00:00Z"},"metrics":{"total_tickets":null,"active_tickets":null,"closed_tickets":null,"avg_first_response_minutes":null,"avg_resolution_minutes":null,"avg_response_minutes":null,"sla_violations_count":null,"sla_compliance_percent":null,"fcr_percent":null,"csat":{"average":null,"positive_percent":null,"rated_count":0}},"dynamics":{"tickets_count":null,"avg_first_response_minutes":null,"avg_resolution_minutes":null}}
```

### B2 — временной ряд

`GET /timeseries`, роль `admin`. Помимо общих фильтров **обязательны** `metric` (`tickets_created`, `avg_first_response_minutes`, `avg_resolution_minutes`) и `granularity` (`day`, `week`, `month`). Интервалы в ответе идут по UTC; пустой интервал имеет `value: null` и `count: 0`.

```bash
curl -sS -G "$BASE/timeseries" -H "Authorization: Bearer $TOKEN" \
  --data-urlencode "from=$FROM" --data-urlencode "to=$TO" \
  --data-urlencode 'metric=avg_first_response_minutes' --data-urlencode 'granularity=day'
```

```json
{"metric":"avg_first_response_minutes","granularity":"day","points":[{"bucket_start":"2026-12-08T00:00:00Z","value":null,"count":0}]}
```

### B3 — оценки CSAT

`GET /csat`, роль `admin`; параметры — общие фильтры B1–B3. CSAT — оценки удовлетворённости клиентов.

```bash
curl -sS -G "$BASE/csat" -H "Authorization: Bearer $TOKEN" \
  --data-urlencode "from=$FROM" --data-urlencode "to=$TO"
```

```json
{"average":null,"positive_percent":null,"rated_count":0,"unrated_count":0,"distribution":[]}
```

### B4 — статистика операторов

`GET /operators/stats`, роль `admin`; параметры `from`, `to`.

```bash
curl -sS -G "$BASE/operators/stats" -H "Authorization: Bearer $TOKEN" \
  --data-urlencode "from=$FROM" --data-urlencode "to=$TO"
```

```json
{"items":[{"operator_id":"00000000-0000-0000-0000-000000000836","closed_tickets":0,"avg_first_response_minutes":null,"sla_compliance_percent":null,"csat":null}]}
```

### B5 — статистика оператора

`GET /operators/{operator_id}/stats`, роль `admin`; `operator_id` — UUID в пути, параметры `from`, `to`. Чужой или неизвестный оператор возвращает `404 NOT_FOUND`.

```bash
curl -sS -G "$BASE/operators/$OPERATOR/stats" -H "Authorization: Bearer $TOKEN" \
  --data-urlencode "from=$FROM" --data-urlencode "to=$TO"
```

```json
{"operator_id":"00000000-0000-0000-0000-000000000836","closed_tickets":0,"avg_first_response_minutes":null,"sla_compliance_percent":null,"csat":null}
```

### B6 — статус тикета

`GET /tickets/{ticket_id}/sla`, роли `admin`, `operator_l1`, `operator_l2`; `ticket_id` — UUID в пути. Неизвестный или недоступный тикет возвращает `404 TICKET_NOT_FOUND`. FRT — время до первого ответа, TTR — время до решения; время рассчитывается по рабочему расписанию.

```bash
curl -sS "$BASE/tickets/$TICKET/sla" -H "Authorization: Bearer $TOKEN"
```

```json
{"ticket_id":"00000000-0000-0000-0000-00000000189d","escalation_level":"l1","sla_status":"warning","is_paused":false,"frt":{"limit_minutes":15,"deadline_at":"2026-12-07T09:15:00Z","remaining_working_minutes":3,"actual_minutes":null,"is_breached":false},"ttr":{"limit_minutes":120,"deadline_at":"2026-12-07T11:00:00Z","remaining_working_minutes":108,"actual_minutes":null,"is_breached":false},"calculated_at":"2026-12-07T09:12:00Z"}
```

### B7 — пакет статусов

`POST /tickets/sla-batch`, роли `admin`, `operator_l1`, `operator_l2`; тело содержит `ticket_ids` — массив UUID длиной до 200, включая повторы. Неизвестные и недоступные ID попадают в `not_found`. Пустой массив допустим.

```bash
curl -sS -X POST "$BASE/tickets/sla-batch" -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -d '{"ticket_ids":["00000000-0000-0000-0000-00000000189d","00000000-0000-0000-0000-000000009999"]}'
```

```json
{"items":[{"ticket_id":"00000000-0000-0000-0000-00000000189d","escalation_level":"l1","sla_status":"warning","is_paused":false,"frt":{"limit_minutes":15,"deadline_at":"2026-12-07T09:15:00Z","remaining_working_minutes":3,"actual_minutes":null,"is_breached":false},"ttr":{"limit_minutes":120,"deadline_at":"2026-12-07T11:00:00Z","remaining_working_minutes":108,"actual_minutes":null,"is_breached":false},"calculated_at":"2026-12-07T09:12:00Z"}],"not_found":["00000000-0000-0000-0000-000000009999"]}
```

Если событие свежего тикета ещё не создало аналитическое состояние, B6 и B7 вычисляют статус по текущему циклу тикета, политике SLA и рабочему расписанию из базы Go API. Такой расчёт выполняется при чтении и не создаёт запись в аналитике; для всего пакета используется один момент расчёта.

## События RabbitMQ

SLA публикует события в exchange `support.events` с ключами маршрутизации `api.sla.metrics_updated` и `api.sla.breached`. Ниже полные примеры из [контрактов](../backend/contracts/events.openapi.yaml) и [тестовых данных](../backend/contracts/testdata/). `event_type` внутри сообщения отличается от ключа маршрутизации. Доставка возможна повторно; потребитель должен учитывать `event_id`.

`api.sla.metrics_updated`:

```json
{"event_id":"12000000-0000-4000-8000-000000000001","event_type":"sla.metrics_updated","schema_version":1,"occurred_at":"2026-11-19T10:15:31Z","company_id":"20000000-0000-4000-8000-000000000001","correlation_id":"32000000-0000-4000-8000-000000000001","payload":{"ticket_id":"40000000-0000-4000-8000-000000000001","frt_deadline":"2026-11-19T10:13:00Z","ttr_deadline":"2026-11-19T12:00:00Z","actual_frt_minutes":7.52,"actual_ttr_minutes":null,"is_frt_breached":false,"is_ttr_breached":false,"is_sla_violated":false,"sla_status":"ok","calculated_at":"2026-11-19T10:15:31Z"}}
```

Обновление публикуется при первой записи метрик или изменении их полей. При закрытии обычно появляется фактический TTR, но отдельное событие на каждое закрытие не гарантируется.

`api.sla.breached`:

```json
{"event_id":"12000000-0000-4000-8000-000000000002","event_type":"sla.breached","schema_version":1,"occurred_at":"2026-11-19T10:13:00Z","company_id":"20000000-0000-4000-8000-000000000001","correlation_id":"32000000-0000-4000-8000-000000000002","payload":{"ticket_id":"40000000-0000-4000-8000-000000000001","metric":"frt","deadline_at":"2026-11-19T10:13:00Z","breached_at":"2026-11-19T10:13:00Z","assigned_operator_id":null,"escalation_level":"l1"}}
```

Формат сообщений панели и подключение описаны отдельно в [контракте WebSocket](../backend/contracts/realtime.md).
