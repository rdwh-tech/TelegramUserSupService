import { useEffect, useRef, useState } from "react";
import { Alert, Box, Card, Stack, Typography } from "@mui/material";
import { ApiError, recoveryDelay } from "../../api/errors";
import type { MiniappApi } from "../../api/miniapp";
import type { ClientTicket } from "../../api/types";
import { M3Button } from "../../ui/M3Button";
import { M3Icon } from "../../ui/M3Icon";
import { ErrorState, LoadingState } from "../../ui/ScreenState";
import { getTicketStatus } from "./status";

export interface TicketScreenProps {
  api: Pick<MiniappApi, "miniHome" | "miniTicket">;
  ticketId: string;
  onBack(): void;
}

export function TicketScreen({ api, ticketId, onBack }: TicketScreenProps) {
  const [ticket, setTicket] = useState<ClientTicket | null>(null);
  const [failed, setFailed] = useState(false);
  const retry = useRef<() => void>(() => {});

  useEffect(() => {
    let pending: AbortController | null = null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let disposed = false;
    let stopped = false;
    let homeLoaded = false;
    let failures = 0;
    let retryAt = 0;
    setTicket(null);
    setFailed(false);

    function schedule(delay: number) {
      clearTimeout(timer);
      if (!disposed && !stopped && !document.hidden) timer = setTimeout(() => void refresh(), delay);
    }

    async function refresh() {
      if (disposed || stopped || pending || document.hidden) return;
      if (Date.now() < retryAt) { schedule(retryAt - Date.now()); return; }
      clearTimeout(timer);
      const request = new AbortController();
      pending = request;
      try {
        if (!homeLoaded) {
          await api.miniHome({ signal: request.signal });
          if (request.signal.aborted || disposed) return;
          homeLoaded = true;
        }
        const result = await api.miniTicket(ticketId, { signal: request.signal });
        if (request.signal.aborted || disposed) return;
        if (typeof result.id !== "string" || result.id.toLowerCase() !== ticketId.toLowerCase() ||
            !Number.isInteger(result.ticketNumber) || result.ticketNumber < 1 ||
            !["new", "in_progress", "waiting_client", "closed"].includes(result.status) ||
            !["l1", "l2"].includes(result.level) || typeof result.assigned !== "boolean") {
          throw new ApiError("UNEXPECTED_RESPONSE");
        }
        setTicket(result);
        setFailed(false);
        failures = 0;
        retryAt = 0;
        schedule(4_000);
      } catch (error) {
        if (request.signal.aborted || disposed) return;
        if (error instanceof ApiError && [401, 403, 404].includes(error.status)) {
          setTicket(null);
          stopped = true;
          if (homeLoaded) onBack();
          else setFailed(true);
        } else {
          setFailed(true);
          if (!(error instanceof ApiError) || [0, 429, 503].includes(error.status)) {
            const delay = recoveryDelay(error, failures++);
            retryAt = Date.now() + delay;
            schedule(delay);
          } else stopped = true;
        }
      } finally {
        if (pending === request) pending = null;
      }
    }

    function onVisibilityChange() {
      if (document.hidden) {
        clearTimeout(timer);
        pending?.abort();
        pending = null;
      } else void refresh();
    }
    const onFocus = () => void refresh();
    retry.current = () => { stopped = false; void refresh(); };
    document.addEventListener("visibilitychange", onVisibilityChange);
    window.addEventListener("focus", onFocus);
    void refresh();
    return () => {
      disposed = true;
      pending?.abort();
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisibilityChange);
      window.removeEventListener("focus", onFocus);
    };
  }, [api, ticketId, onBack]);

  return (
    <Stack spacing={2}>
      {ticket && ticket.id.toLowerCase() === ticketId.toLowerCase() ? (
        <>
          <Card elevation={0} sx={{ p: 2, borderRadius: 2, border: "1px solid", borderColor: "divider", bgcolor: "background.paper", boxShadow: "none" }}>
            <Stack spacing={1}>
              <Stack direction="row" spacing={1} sx={{ alignItems: "center" }}>
                <Box color="primary.main" aria-hidden="true"><M3Icon name="chat" /></Box>
                <Typography variant="h6" component="h1" sx={{ fontWeight: 600 }}>Обращение <Box component="span" color="primary.main">#{ticket.ticketNumber}</Box></Typography>
              </Stack>
              <Typography role="status" variant="body1" color="text.secondary">{getTicketStatus(ticket).label}</Typography>
            </Stack>
          </Card>
          {failed && <Alert severity="error" action={<M3Button variant="outlined" color="inherit" size="small" onClick={() => retry.current()}>Повторить</M3Button>}>Не удалось обновить обращение</Alert>}
        </>
      ) : failed ? <ErrorState title="Не удалось загрузить обращение" onRetry={() => retry.current()} /> : <LoadingState title="Загрузка обращения…" />}
      <M3Button fullWidth variant="outlined" onClick={onBack}>На главную</M3Button>
    </Stack>
  );
}
