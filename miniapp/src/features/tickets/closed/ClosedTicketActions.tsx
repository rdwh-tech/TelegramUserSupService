import { useEffect, useRef, useState } from "react";
import { Alert, Stack, Typography } from "@mui/material";
import { ApiError, recoveryDelay } from "../../../api/errors";
import type { MiniappApi } from "../../../api/miniapp";
import type { ClientTicket } from "../../../api/types";
import { M3Button } from "../../../ui/M3Button";
import { getTicketStatus } from "../status";

interface ClosedTicketActionsProps {
  api: Pick<MiniappApi, "miniRate" | "miniReopen">;
  ticket: ClientTicket;
  ready: boolean;
  checkSession(): boolean;
  onRefresh(): void;
  onBack(): void;
}

type Action = { kind: "rating"; score: number } | { kind: "reopen" };
type Operation = Action & { cycle: number; idempotencyKey: string };

export function ClosedTicketActions({ api, ticket, ready, checkSession, onRefresh, onBack }: ClosedTicketActionsProps) {
  const [score, setScore] = useState<number | null>(null);
  const [retry, setRetry] = useState<Operation | null>(null);
  const [busy, setBusy] = useState(false);
  const [waiting, setWaiting] = useState(false);
  const [errorText, setErrorText] = useState("");
  const [rated, setRated] = useState(false);
  const [reopened, setReopened] = useState(false);
  const pending = useRef<AbortController | null>(null);
  const failures = useRef(0);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  useEffect(() => () => {
    pending.current?.abort();
    clearTimeout(timer.current);
  }, []);

  const status = getTicketStatus(ticket);
  const canRate = status.canRate && !rated;
  const canReopen = status.canReopen && !reopened;
  const retryAllowed = retry?.cycle === ticket.cycle && (retry.kind === "rating" ? canRate : canReopen);
  const locked = busy || waiting || !ready || Boolean(retryAllowed);

  async function submit(action: Action) {
    if (pending.current || waiting || !ready || !checkSession()) return;
    if (action.kind === "rating" ? !canRate || !Number.isInteger(action.score) || action.score < 1 || action.score > 5 : !canReopen) return;
    const operation: Operation = retryAllowed ? retry : { ...action, cycle: ticket.cycle, idempotencyKey: crypto.randomUUID() };
    const request = new AbortController();
    pending.current = request;
    setBusy(true);
    setErrorText("");
    const options = { signal: request.signal, idempotencyKey: operation.idempotencyKey };
    try {
      if (operation.kind === "rating") {
        const result = await api.miniRate(ticket.id, operation.cycle, operation.score, options);
        if (request.signal.aborted || !checkSession()) return;
        if (result?.score !== operation.score || !Number.isFinite(Date.parse(result.ratedAt))) throw new ApiError("UNEXPECTED_RESPONSE");
        setRated(true);
      } else {
        const result = await api.miniReopen(ticket.id, operation.cycle, options);
        if (request.signal.aborted || !checkSession()) return;
        if (typeof result?.id !== "string" || result.id.toLowerCase() !== ticket.id.toLowerCase() || !Number.isSafeInteger(result.cycle) || result.cycle !== operation.cycle + 1 || result.status !== "new" || result.level !== "l1" || result.assigned) throw new ApiError("UNEXPECTED_RESPONSE");
        setReopened(true);
      }
      setRetry(null);
      failures.current = 0;
      onRefresh();
    } catch (error) {
      if (request.signal.aborted || !checkSession()) return;
      if (error instanceof ApiError && [401, 403, 404].includes(error.status)) {
        onBack();
      } else if (error instanceof ApiError && error.status === 409) {
        setRetry(null);
        if (error.code === "ALREADY_RATED") setRated(true);
        setErrorText("Состояние обращения изменилось. Проверяем актуальные данные.");
        onRefresh();
      } else if (error instanceof ApiError && error.status >= 400 && error.status < 500 && error.status !== 429) {
        setRetry(null);
        setErrorText("Действие отклонено. Проверьте данные обращения.");
        onRefresh();
      } else {
        setRetry(operation);
        setErrorText("Не удалось подтвердить действие. Повторите запрос.");
        if (error instanceof ApiError && [429, 503].includes(error.status)) {
          setWaiting(true);
          timer.current = setTimeout(() => setWaiting(false), recoveryDelay(error, failures.current++));
        }
      }
    } finally {
      if (pending.current === request) pending.current = null;
      if (!request.signal.aborted) setBusy(false);
    }
  }

  if (!canRate && !canReopen && !rated && !errorText) return null;
  return (
    <Stack spacing={1} sx={{ flexShrink: 0 }}>
      {rated && <Alert severity="success">Спасибо за оценку!</Alert>}
      {errorText && <Alert severity="warning">{errorText}</Alert>}
      {canRate && <>
        <Typography variant="body1" sx={{ fontWeight: 600 }}>Оцените поддержку</Typography>
        <Stack direction="row" spacing={1}>
          {[1, 2, 3, 4, 5].map(value => (
            <M3Button key={value} fullWidth variant={score === value ? "contained" : "outlined"} aria-pressed={score === value} disabled={locked} onClick={() => setScore(value)} sx={{ minWidth: 0 }}>{value}</M3Button>
          ))}
        </Stack>
        <M3Button fullWidth variant="contained" disabled={locked || score === null} onClick={() => { if (score !== null) void submit({ kind: "rating", score }); }}>Отправить оценку</M3Button>
      </>}
      {canReopen && <M3Button fullWidth variant="outlined" disabled={locked} onClick={() => void submit({ kind: "reopen" })}>Переоткрыть обращение</M3Button>}
      {retryAllowed && <M3Button variant="contained" disabled={waiting || !ready} isLoading={busy} onClick={() => void submit(retry)}>Повторить действие</M3Button>}
    </Stack>
  );
}
