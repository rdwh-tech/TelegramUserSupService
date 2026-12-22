import { Alert, Box, Card, Stack, Typography } from "@mui/material";
import type { MiniappApi } from "../../api/miniapp";
import { useChatSync } from "../chat/sync";
import { MessageComposer } from "../chat/MessageComposer";
import { MessageHistory } from "../chat/MessageHistory";
import { M3Button } from "../../ui/M3Button";
import { M3Icon } from "../../ui/M3Icon";
import { ErrorState, LoadingState } from "../../ui/ScreenState";
import { ClosedTicketActions } from "./closed/ClosedTicketActions";
import { getTicketStatus } from "./status";

export interface TicketScreenProps {
  api: Pick<MiniappApi, "miniHome" | "miniTicket" | "miniMessages" | "miniSend" | "miniDownload" | "miniRate" | "miniReopen">;
  ticketId: string;
  onBack(): void;
  checkSession(): boolean;
}

export function TicketScreen({ api, ticketId, onBack, checkSession }: TicketScreenProps) {
  const { ticket, history, failed, loading, loadOlder, retry, acceptSent, refreshTicket } = useChatSync({ api, ticketId, onBack, checkSession });

  return (
    <Stack spacing={2} sx={{ height: "100%", minHeight: 0 }}>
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
          {failed && <Alert severity="error" action={<M3Button variant="outlined" color="inherit" size="small" onClick={() => retry()}>Повторить</M3Button>}>Не удалось обновить обращение</Alert>}
          <MessageHistory history={history} loading={loading || failed} onLoadOlder={loadOlder} api={api} checkSession={checkSession} />
          {ticket.status === "closed" && <ClosedTicketActions key={ticket.cycle} api={api} ticket={ticket} ready={history.loaded && !failed && !loading} checkSession={checkSession} onRefresh={refreshTicket} onBack={onBack} />}
          <MessageComposer key={ticket.id} api={api} ticket={ticket} ready={history.loaded && !failed && !loading} checkSession={checkSession} onSent={acceptSent} onRefresh={refreshTicket} onBack={onBack} />
        </>
      ) : failed ? <ErrorState title="Не удалось загрузить обращение" onRetry={() => retry()} /> : <LoadingState title="Загрузка обращения…" />}
      <M3Button fullWidth variant="outlined" onClick={onBack}>На главную</M3Button>
    </Stack>
  );
}
