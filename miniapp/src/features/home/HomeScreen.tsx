import { useEffect, useRef, useState } from "react";
import { Alert, Box, Card, Paper, Stack, Typography } from "@mui/material";
import type { MiniappApi } from "../../api/miniapp";
import { isRichText, type ClientTicket, type HomeResponse } from "../../api/types";
import { ApiError, recoveryDelay } from "../../api/errors";
import { M3Button } from "../../ui/M3Button";
import { M3Icon } from "../../ui/M3Icon";
import { RichText } from "../../ui/RichText";
import { getTicketStatus } from "../tickets/status";
import { ErrorState, LoadingState } from "../../ui/ScreenState";

export interface HomeScreenProps {
  api: Pick<MiniappApi, "miniHome">;
  onOpenTicket(ticketId: string): void;
  onOpenHelp(): void;
  onOpenNews(): void;
  onCreate(): void;
}

const HOME_INTERVAL = 15_000;

function isTicketCard(ticket: ClientTicket | null): boolean {
  return ticket === null || (typeof ticket?.id === "string" && Number.isInteger(ticket?.ticketNumber));
}

function ActiveCard({ ticket, onOpen }: { ticket: ClientTicket; onOpen(): void }) {
  return (
    <Paper elevation={0} sx={{
      p: 2, borderRadius: 2, border: "1px solid",
      bgcolor: (theme) => theme.palette.mode === "dark" ? "rgba(255, 186, 40, 0.12)" : "#FFF8E1",
      borderColor: (theme) => theme.palette.mode === "dark" ? "rgba(255, 186, 40, 0.3)" : "#FFE08A",
      boxShadow: (theme) => theme.palette.mode === "dark" ? "none" : "0 2px 8px rgba(154, 107, 0, 0.08)",
    }}>
      <Stack spacing={2}>
        <Stack direction="row" spacing={1.75} sx={{ alignItems: "center" }}>
          <Box aria-hidden="true" sx={{
            width: 44, height: 44, borderRadius: 1.5, flexShrink: 0, display: "grid", placeItems: "center",
            bgcolor: (theme) => theme.palette.mode === "dark" ? "rgba(255, 186, 40, 0.2)" : "#FFEBA7",
            color: (theme) => theme.palette.mode === "dark" ? "#ffb951" : "#9A6B00",
          }}><M3Icon name="chat" /></Box>
          <Box sx={{ minWidth: 0 }}>
            <Typography variant="subtitle2" sx={{ fontWeight: 600, color: (theme) => theme.palette.mode === "dark" ? "warning.main" : "#7A4E00" }}>Активное обращение</Typography>
            <Typography variant="body2" sx={{ mt: 0.25, color: (theme) => theme.palette.mode === "dark" ? "text.secondary" : "#523600" }}>Обращение <strong>#{ticket.ticketNumber}</strong></Typography>
            <Typography variant="body2" color="text.secondary">{getTicketStatus(ticket).label}</Typography>
          </Box>
        </Stack>
        <M3Button fullWidth variant="contained" onClick={onOpen} startIcon={<M3Icon name="chat" size={18} />} sx={{
          bgcolor: (theme) => theme.palette.mode === "dark" ? "warning.main" : "#9A6B00",
          color: (theme) => theme.palette.mode === "dark" ? "#1A1100" : "#FFFFFF",
          "&:hover": { bgcolor: (theme) => theme.palette.mode === "dark" ? "warning.light" : "#7A4E00" },
        }}>Продолжить диалог</M3Button>
      </Stack>
    </Paper>
  );
}

function ClosedCard({ ticket, onOpen }: { ticket: ClientTicket; onOpen(): void }) {
  return (
    <Card elevation={0} sx={{ p: 2, borderRadius: 2, border: "1px solid", borderColor: "divider", bgcolor: "background.paper", boxShadow: "none" }}>
      <Stack spacing={1.5}>
        <Stack direction="row" spacing={1} sx={{ alignItems: "center" }}>
          <Box color="primary.main" aria-hidden="true"><M3Icon name="task_alt" size={18} /></Box>
          <Typography variant="subtitle2" sx={{ fontWeight: 600 }}>Последнее закрытое обращение</Typography>
        </Stack>
        <Stack direction="row" spacing={1} sx={{ alignItems: "center" }}>
          <Typography variant="subtitle2" color="primary.main" sx={{ fontWeight: 600 }}>#{ticket.ticketNumber}</Typography>
          <Typography variant="caption" color="text.secondary">Закрыто</Typography>
        </Stack>
        <M3Button variant="outlined" fullWidth onClick={onOpen}>Открыть обращение</M3Button>
      </Stack>
    </Card>
  );
}

export function HomeScreen({ api, onOpenTicket, onOpenHelp, onOpenNews, onCreate }: HomeScreenProps) {
  const [data, setData] = useState<HomeResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const retry = useRef<() => void>(() => {});

  useEffect(() => {
    let pending: AbortController | null = null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let failures = 0;
    let retryAt = 0;
    let stopped = false;
    let disposed = false;

    function schedule(delay: number) {
      clearTimeout(timer);
      if (!disposed && !document.hidden && !stopped) timer = setTimeout(() => void refresh(), delay);
    }

    async function refresh() {
      if (disposed || document.hidden || pending || stopped) return;
      if (Date.now() < retryAt) { schedule(retryAt - Date.now()); return; }
      clearTimeout(timer);
      const request = new AbortController();
      pending = request;
      setLoading(true);
      try {
        const result = await api.miniHome({ signal: request.signal });
        if (request.signal.aborted || disposed) return;
        if (typeof result.companyName !== "string" || !isRichText(result.welcome) ||
            !isTicketCard(result.active) || !isTicketCard(result.lastClosed) ||
            (result.pendingRatingId !== null && typeof result.pendingRatingId !== "string")) {
          throw new ApiError("UNEXPECTED_RESPONSE");
        }
        setData(result);
        setFailed(false);
        failures = 0;
        retryAt = 0;
        schedule(HOME_INTERVAL);
      } catch (error) {
        if (request.signal.aborted || disposed) return;
        setFailed(true);
        if (error instanceof ApiError && error.status === 404) {
          setData(null);
          stopped = true;
        } else if (!(error instanceof ApiError) || error.status === 429 || error.status === 503 || error.status === 0 || error.code === "UNEXPECTED_RESPONSE") {
          const delay = recoveryDelay(error, failures++);
          retryAt = Date.now() + delay;
          schedule(delay);
        } else {
          stopped = true;
        }
      } finally {
        if (pending === request) {
          pending = null;
          if (!request.signal.aborted && !disposed) setLoading(false);
        }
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
    retry.current = () => {
      stopped = false;
      void refresh();
    };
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
  }, [api]);

  if (!data) {
    return failed ? <ErrorState title="Не удалось загрузить главную" onRetry={() => retry.current()} /> : <LoadingState title="Загрузка поддержки…" />;
  }

  return (
    <Stack spacing={2.5}>
      <Box>
        <Typography variant="h5" component="h1" sx={{ fontWeight: 600, overflowWrap: "anywhere" }}>{data.companyName}</Typography>
        <Typography component="div" variant="body1" color="text.secondary" sx={{ mt: 1 }}><RichText {...data.welcome} /></Typography>
      </Box>
      {failed && <Alert severity="error" icon={<M3Icon name="wifi_off" size={20} />} action={
        <M3Button size="small" variant="outlined" color="inherit" onClick={() => retry.current()}>Повторить</M3Button>
      }>Не удалось обновить данные</Alert>}
      {data.active ? (
        <ActiveCard ticket={data.active} onOpen={() => onOpenTicket(data.active!.id)} />
      ) : (
        <M3Button variant="contained" fullWidth startIcon={<M3Icon name="add" size={20} />} disabled={loading || failed} onClick={onCreate}>Создать обращение</M3Button>
      )}
      {data.lastClosed && <ClosedCard ticket={data.lastClosed} onOpen={() => onOpenTicket(data.lastClosed!.id)} />}
      {data.pendingRatingId && (
        <M3Button variant="outlined" fullWidth startIcon={<M3Icon name="star" size={20} />} onClick={() => onOpenTicket(data.pendingRatingId!)}>Оценить обращение</M3Button>
      )}
      <Stack spacing={1}>
        <M3Button variant="outlined" fullWidth startIcon={<M3Icon name="help" />} onClick={onOpenHelp}>Справка</M3Button>
        <M3Button variant="outlined" fullWidth startIcon={<M3Icon name="campaign" />} onClick={onOpenNews}>Объявления</M3Button>
      </Stack>
    </Stack>
  );
}
