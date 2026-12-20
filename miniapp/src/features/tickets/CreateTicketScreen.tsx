import { useEffect, useRef, useState } from "react";
import { Alert, Stack } from "@mui/material";
import { ApiError, recoveryDelay } from "../../api/errors";
import type { MiniappApi } from "../../api/miniapp";
import { M3Button } from "../../ui/M3Button";
import { EmptyState } from "../../ui/ScreenState";

export interface CreateTicketScreenProps {
  api: Pick<MiniappApi, "miniCreate" | "miniHome">;
  onOpenTicket(ticketId: string): void;
  onBack(): void;
}

export function CreateTicketScreen({ api, onOpenTicket, onBack }: CreateTicketScreenProps) {
  const pending = useRef<AbortController | null>(null);
  const key = useRef<string | null>(null);
  const reconcile = useRef(false);
  const failures = useRef(0);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const [waiting, setWaiting] = useState(false);
  const [terminal, setTerminal] = useState(false);

  useEffect(() => () => {
    pending.current?.abort();
    clearTimeout(timer.current);
  }, []);

  async function confirm() {
    if (pending.current || waiting || terminal) return;
    const request = new AbortController();
    pending.current = request;
    setBusy(true);
    setFailed(false);
    try {
      if (!reconcile.current) {
        key.current ??= crypto.randomUUID();
        try {
          const ticket = await api.miniCreate({ idempotencyKey: key.current, signal: request.signal });
          if (!request.signal.aborted) onOpenTicket(ticket.id);
          return;
        } catch (error) {
          if (request.signal.aborted) return;
          if (!(error instanceof ApiError && error.code === "CLIENT_ACTIVE_TICKET_EXISTS")) throw error;
          reconcile.current = true;
        }
      }
      const home = await api.miniHome({ signal: request.signal });
      if (request.signal.aborted) return;
      if (home.active && home.active.status !== "closed") onOpenTicket(home.active.id);
      else onBack();
    } catch (error) {
      if (request.signal.aborted) return;
      if (error instanceof ApiError && [401, 403, 404].includes(error.status)) { onBack(); return; }
      setFailed(true);
      if (error instanceof ApiError && (error.status === 429 || error.status === 503)) {
        setWaiting(true);
        timer.current = setTimeout(() => setWaiting(false), recoveryDelay(error, failures.current++));
      } else if (error instanceof ApiError && error.status >= 400 && error.status < 500) setTerminal(true);
    } finally {
      if (!request.signal.aborted) {
        pending.current = null;
        setBusy(false);
      }
    }
  }

  return (
    <Stack spacing={2}>
      <EmptyState title="Новое обращение" description="Подтвердите создание обращения в службу поддержки." icon="chat" />
      {failed && <Alert severity="error">{reconcile.current ? "Не удалось получить активное обращение." : "Не удалось создать обращение."}</Alert>}
      <M3Button fullWidth variant="contained" onClick={() => void confirm()} isLoading={busy} disabled={waiting || terminal}>
        {failed ? "Повторить" : "Создать обращение"}
      </M3Button>
      <M3Button fullWidth variant="outlined" disabled={busy} onClick={onBack}>Отмена</M3Button>
    </Stack>
  );
}
