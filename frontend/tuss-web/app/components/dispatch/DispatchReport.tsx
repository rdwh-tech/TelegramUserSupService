import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  Alert,
  Button,
  LinearProgress,
  MenuItem,
  Paper,
  Stack,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  TextField,
  Typography,
} from "@mui/material";
import { useAuth } from "~/context/AuthContext";
import { getDispatchReport, type DispatchStats } from "~/api/analytics";
import type { AnalyticsFilter, OperatorPerformanceItem } from "~/types/analytics";

function Row({ name, stats: s }: { name: string; stats: DispatchStats }) {
  return (
    <TableRow>
      <TableCell>{name}</TableCell>
      {[
        s.accepted,
        s.skipped,
        s.expired,
        s.cancelled,
        s.acceptanceRate == null ? "—" : Math.round(s.acceptanceRate * 1000) / 10 + "%",
        s.medianAcceptSeconds == null ? "—" : Math.round(s.medianAcceptSeconds) + " с",
        s.medianQueueSeconds == null ? "—" : Math.round(s.medianQueueSeconds) + " с",
      ].map((value, i) => (
        <TableCell align="right" key={i}>
          {value}
        </TableCell>
      ))}
    </TableRow>
  );
}
export function DispatchReport({
  filter,
  operators,
}: {
  filter: Partial<AnalyticsFilter>;
  operators: OperatorPerformanceItem[];
}) {
  const { user } = useAuth();
  const [level, setLevel] = useState("");
  const span =
    filter.endDate && filter.startDate ? Date.parse(filter.endDate) - Date.parse(filter.startDate) : 0;
  const valid = span > 0 && span <= 90 * 86400000;
  const query = useQuery({
    queryKey: ["dispatch", "report", user?.companyId, filter, level],
    queryFn: () => getDispatchReport(filter, level || undefined),
    enabled: valid,
    retry: false,
    refetchInterval: 60000,
  });
  return (
    <Paper sx={{ p: 2.5, my: 3 }} variant="outlined">
      <Stack
        direction="row"
        sx={{ justifyContent: "space-between", alignItems: "center", gap: 1, flexWrap: "wrap" }}
      >
        <div>
          <Typography variant="h6">Распределение тикетов</Typography>
          <Typography variant="body2" color="text.secondary">
            За выбранный период и по выбранному оператору · время в медианах
          </Typography>
        </div>
        <TextField
          label="Линия"
          size="small"
          select
          value={level}
          sx={{ minWidth: 144 }}
          onChange={(e) => setLevel(e.target.value)}
        >
          <MenuItem value="">Обе линии</MenuItem>
          <MenuItem value="l1">L1</MenuItem>
          <MenuItem value="l2">L2</MenuItem>
        </TextField>
      </Stack>
      {!valid && <Alert severity="info">Выберите период до 90 дней.</Alert>}
      {query.isLoading && <LinearProgress />}
      {query.error && (
        <Alert severity="warning" action={<Button onClick={() => query.refetch()}>Обновить отчёт</Button>}>
          {query.data ? "Показаны устаревшие данные" : "Отчёт временно недоступен"}
        </Alert>
      )}
      {query.data && (
        <TableContainer>
          <Table size="small">
            <TableHead>
              <TableRow>
                {[
                  "Оператор",
                  "Принято",
                  "Пропущено",
                  "Истекло",
                  "Отменено",
                  "Доля принятых",
                  "До принятия",
                  "В очереди",
                ].map((title, i) => (
                  <TableCell key={title} align={i ? "right" : "left"}>
                    {title}
                  </TableCell>
                ))}
              </TableRow>
            </TableHead>
            <TableBody>
              <Row name="Итого" stats={query.data.total} />
              {query.data.rows.map((row) => (
                <Row
                  key={row.operatorId + row.level}
                  name={
                    (operators.find((o) => o.operatorId === row.operatorId)?.fullName ?? row.operatorId) +
                    " · " +
                    row.level.toUpperCase()
                  }
                  stats={row.stats}
                />
              ))}
            </TableBody>
          </Table>
        </TableContainer>
      )}
    </Paper>
  );
}
