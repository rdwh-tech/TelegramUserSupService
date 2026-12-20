import { useEffect, useRef, useState } from "react";
import { Alert, Stack, TextField } from "@mui/material";
import { ApiError, recoveryDelay } from "../../api/errors";
import type { MiniappApi } from "../../api/miniapp";
import type { ClientMessage, ClientTicket } from "../../api/types";
import { M3Button } from "../../ui/M3Button";
import { createTextOperation, isValidMessageText, type TextOperation } from "./outbox";
import { validateMessage } from "./sync";

interface MessageComposerProps {
  api: Pick<MiniappApi, "miniSend">;
  ticket: ClientTicket;
  ready: boolean;
  checkSession(): boolean;
  onSent(message: ClientMessage): void;
  onRefresh(): void;
  onBack(): void;
}

export function MessageComposer({ api, ticket, ready, checkSession, onSent, onRefresh, onBack }: MessageComposerProps) {
  const [text, setText] = useState("");
  const [operation, setOperation] = useState<TextOperation | null>(null);
  const [errorText, setErrorText] = useState("");
  const [waiting, setWaiting] = useState(false);
  const pending = useRef<AbortController | null>(null);
  const failures = useRef(0);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  useEffect(() => () => {
    pending.current?.abort();
    clearTimeout(timer.current);
  }, []);

  const closed = ticket.status === "closed";
  const busy = operation?.state === "sending";
  const stale = operation !== null && operation.cycle !== ticket.cycle;
  const retry = operation?.state === "retry" && !stale;
  const rejected = operation?.state === "rejected";
  const locked = busy || retry || stale;
  const invalid = text.length > 0 && !isValidMessageText(text);

  async function send() {
    if (pending.current || waiting || closed || stale || rejected || !ready || !checkSession() || !isValidMessageText(text)) return;
    const next = retry ? { ...operation, state: "sending" as const } : createTextOperation(ticket.id, ticket.cycle, text);
    const request = new AbortController();
    pending.current = request;
    setOperation(next);
    setErrorText("");
    try {
      const message = await api.miniSend(next.ticketId, { cycle: next.cycle, text: next.text }, { idempotencyKey: next.idempotencyKey, signal: request.signal });
      if (request.signal.aborted || !checkSession()) return;
      validateMessage(message, next.ticketId);
      if (message.sender !== "client") throw new ApiError("UNEXPECTED_RESPONSE");
      onSent(message);
      setText("");
      setOperation(null);
      failures.current = 0;
    } catch (error) {
      if (request.signal.aborted || !checkSession()) return;
      if (error instanceof ApiError && [401, 403, 404].includes(error.status)) {
        onBack();
        return;
      }
      if (error instanceof ApiError && ["STALE_CYCLE", "TICKET_CLOSED"].includes(error.code)) {
        setOperation({ ...next, state: "rejected" });
        setErrorText("Состояние обращения изменилось. Черновик сохранён.");
        onRefresh();
      } else if (error instanceof ApiError && error.status >= 400 && error.status < 500 && error.status !== 429) {
        setOperation({ ...next, state: "rejected" });
        setErrorText(error.code === "IDEMPOTENCY_MISMATCH" ? "Повтор остановлен. Проверьте и исправьте текст сообщения." : "Сообщение отклонено. Проверьте и исправьте текст.");
      } else {
        setOperation({ ...next, state: "retry" });
        setErrorText("Не удалось подтвердить отправку. Повторите отправку сообщения.");
        if (error instanceof ApiError && [429, 503].includes(error.status)) {
          setWaiting(true);
          timer.current = setTimeout(() => setWaiting(false), recoveryDelay(error, failures.current++));
        }
      }
    } finally {
      if (pending.current === request) pending.current = null;
    }
  }

  if (closed && !text) return null;
  return (
    <Stack spacing={1}>
      {errorText && <Alert severity="error">{errorText}</Alert>}
      {stale && <Alert severity="warning">Начался новый цикл обращения. Подтвердите использование черновика.</Alert>}
      <TextField
        label="Сообщение" multiline minRows={2} maxRows={4} fullWidth value={text}
        disabled={locked || closed} error={invalid || rejected}
        helperText={invalid ? "Максимум 4000 знаков" : `${Array.from(text).length} / 4000`}
        onChange={event => {
          setText(event.target.value);
          if (rejected) { setOperation(null); setErrorText(""); failures.current = 0; }
        }}
      />
      {!closed && stale && !busy ? (
        <M3Button variant="outlined" disabled={!ready || waiting} onClick={() => { setOperation(null); setErrorText(""); failures.current = 0; }}>Использовать черновик</M3Button>
      ) : (
        <M3Button variant="contained" fullWidth isLoading={busy} disabled={closed || !ready || waiting || rejected || !isValidMessageText(text)} onClick={() => void send()}>
          {retry ? "Повторить отправку" : "Отправить"}
        </M3Button>
      )}
    </Stack>
  );
}
