import { useState } from "react";
import { useQuery, useQueryClient, useMutation } from "@tanstack/react-query";
import {
  Alert,
  Button,
  Chip,
  Dialog,
  DialogTitle,
  DialogContent,
  DialogActions,
  Paper,
  Stack,
  TextField,
  Typography,
} from "@mui/material";
import { useDispatchDesk } from "~/context/DispatchContext";
import { useAuth } from "~/context/AuthContext";
import { dispatchApi, dispatchError, labels, type Settings } from "~/api/dispatch";
import { ticketsApi } from "~/api/tickets";
import type { StaffMember } from "~/types/company";

export function ModeControl() {
  const state = useDispatchDesk();
  const settings = state?.settings;
  const [editing, setEditing] = useState<Settings>();
  const save = useMutation({
    mutationFn: (current: Settings) =>
      dispatchApi.mode(current.mode === "auto" ? "manual" : "auto", current.version),
    onSettled: () => {
      setEditing(undefined);
      state?.refresh();
    },
  });
  if (!state) return null;
  const auto = settings?.mode === "auto";
  return (
    <Paper variant="outlined" sx={{ p: 2.5, mb: 3 }}>
      <Stack
        direction={{ xs: "column", sm: "row" }}
        sx={{ alignItems: { sm: "center" }, justifyContent: "space-between", gap: 2 }}
      >
        <div>
          <Typography variant="h6">Распределение тикетов</Typography>
          <Typography variant="body2" color="text.secondary">
            {settings
              ? auto
                ? "Автоматическое · " +
                  settings.offerSeconds +
                  " с на принятие · пропусков подряд до " +
                  settings.skipLimit
                : "Ручное · операторы выбирают обращения из очереди"
              : "Режим пока неизвестен"}
          </Typography>
        </div>
        {settings ? (
          <Button variant="outlined" onClick={() => setEditing(settings)}>
            {auto ? "Перейти на ручное" : "Включить автоматическое"}
          </Button>
        ) : (
          <Button onClick={() => state.refresh()}>Обновить режим</Button>
        )}
      </Stack>
      {save.error && <Alert severity="warning">{dispatchError(save.error)}</Alert>}
      {editing && (
        <Dialog open onClose={() => !save.isPending && setEditing(undefined)}>
          <DialogTitle>Изменить распределение?</DialogTitle>
          <DialogContent>
            {editing.mode === "auto"
              ? "Открытые предложения будут отменены без штрафа. Операторы смогут брать тикеты вручную."
              : "Доступные операторы начнут получать предложения из текущих очередей. Ручной захват будет отключён."}{" "}
            Назначенные тикеты останутся у операторов.
          </DialogContent>
          <DialogActions>
            <Button disabled={save.isPending} onClick={() => setEditing(undefined)}>
              Отмена
            </Button>
            <Button disabled={save.isPending} variant="contained" onClick={() => save.mutate(editing)}>
              Подтвердить
            </Button>
          </DialogActions>
        </Dialog>
      )}
    </Paper>
  );
}

function Release({ id, owner, close }: { id: string; owner: string; close: () => void }) {
  const cache = useQueryClient();
  const [input, setInput] = useState({ reason: "", key: crypto.randomUUID() });
  const ticket = useQuery({
    queryKey: ["release-ticket", id],
    queryFn: () => ticketsApi.getTicketById(id),
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  const assignment = ticket.data?.assignedOperatorId === owner ? ticket.data.assignmentId : null;
  const send = useMutation({
    mutationFn: (assignmentId: string) =>
      dispatchApi.release(id, assignmentId, input.reason.trim(), input.key),
    onSuccess: close,
    onSettled: () => {
      void cache.invalidateQueries({ queryKey: ["dispatch", "operators"] });
      void cache.invalidateQueries({ queryKey: ["company", "staff"] });
    },
  });
  return (
    <Dialog open fullWidth onClose={() => !send.isPending && close()}>
      <DialogTitle>Вернуть тикет {ticket.data && "№" + ticket.data.ticketNumber} в очередь?</DialogTitle>
      <DialogContent>
        <Typography variant="body2" sx={{ mb: 2 }}>
          Оператор потеряет назначение. Причину увидит только администратор в журнале действий.
        </Typography>
        {send.error && <Alert severity="warning">{dispatchError(send.error)}</Alert>}
        {!ticket.isLoading && !assignment && (
          <Alert severity="warning">Назначение недоступно. Проверьте карточку тикета.</Alert>
        )}
        <TextField
          fullWidth
          multiline
          label="Причина возврата"
          required
          disabled={send.isPending}
          value={input.reason}
          onChange={(e) => setInput({ reason: e.target.value, key: crypto.randomUUID() })}
          slotProps={{ htmlInput: { maxLength: 500 } }}
        />
      </DialogContent>
      <DialogActions>
        <Button disabled={send.isPending} onClick={close}>
          Отмена
        </Button>
        <Button
          color="warning"
          variant="contained"
          disabled={!assignment || !input.reason.trim() || send.isPending}
          onClick={() => assignment && send.mutate(assignment)}
        >
          Вернуть в очередь
        </Button>
      </DialogActions>
    </Dialog>
  );
}

export function StaffDispatch({ staff }: { staff: StaffMember[] }) {
  const { user } = useAuth();
  const scope = user?.companyId + ":" + user?.id + ":" + user?.role;
  const [ticket, setTicket] = useState<{ id: string; owner: string }>();
  const rows = useQuery({
    queryKey: ["dispatch", "operators", scope],
    queryFn: dispatchApi.operators,
    refetchInterval: 15000,
    retry: false,
  });
  const wait = useQuery({
    queryKey: ["dispatch", "wait", scope],
    refetchInterval: 15000,
    retry: false,
    queryFn: async () => {
      const lines = await Promise.all([
        ticketsApi.getNewTicketsQueue(),
        ticketsApi.getEscalatedTicketsQueue(),
      ]);
      return lines.map((line) => {
        const times = line.flatMap((t) => (t.queuedAt ? [Date.parse(t.queuedAt)] : []));
        return times.length
          ? Math.max(0, Math.floor((Date.now() - Math.min(...times)) / 60000)) + " мин"
          : "нет очереди";
      });
    },
  });
  return (
    <Paper variant="outlined" sx={{ p: 2.5, mb: 3 }}>
      <Typography variant="h6">Доступность операторов</Typography>
      <Typography color="text.secondary" variant="body2" sx={{ mb: 1 }}>
        Максимальное ожидание · L1 {wait.data?.[0] ?? "—"} · L2 {wait.data?.[1] ?? "—"}
      </Typography>
      {rows.error && <Alert severity="warning">Нет актуальных данных о доступности</Alert>}
      {rows.data?.map((p) => {
        const person = staff.find((member) => member.id === p.operatorId);
        return (
          <Stack
            key={p.operatorId}
            direction="row"
            sx={{
              gap: 1,
              alignItems: "center",
              flexWrap: "wrap",
              py: 1,
              borderTop: 1,
              borderColor: "divider",
            }}
          >
            <Typography sx={{ flex: 1, minWidth: 160, overflowWrap: "anywhere" }}>
              {person?.fullName ?? p.operatorId} · {p.level.toUpperCase()}
            </Typography>
            <Chip
              size="small"
              variant="outlined"
              color={p.online ? "success" : "default"}
              label={p.online ? "На связи" : "Нет связи"}
            />
            <Typography variant="body2">
              {p.activeTicketId ? "Занят · после тикета — " : ""}
              {labels[p.availability]} · пропуски {p.skipsUsed}/2
            </Typography>
            {p.activeTicketId && (
              <Button
                color="warning"
                onClick={() => setTicket({ id: p.activeTicketId!, owner: p.operatorId })}
              >
                Вернуть тикет {person?.activeTicketNumber ? "№" + person.activeTicketNumber : ""}
              </Button>
            )}
          </Stack>
        );
      })}
      {ticket && <Release {...ticket} close={() => setTicket(undefined)} />}
    </Paper>
  );
}
