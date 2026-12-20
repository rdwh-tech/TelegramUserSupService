import { RichText, type Format } from "~/components/shared/RichText";
import { FormatTools, unresolved } from "~/components/shared/FormatTools";
import { usePreview } from "~/components/shared/FormatTools";
import { useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  LinearProgress,
  Paper,
  Stack,
  TextField,
  Typography,
} from "@mui/material";
import { RoleGuard } from "~/components/auth/RoleGuard";
import { useAuth } from "~/context/AuthContext";
import { broadcastsApi } from "~/api/broadcasts";

export function meta() {
  return [{ title: "Рассылки — TUSS" }];
}

export default function BroadcastRoute() {
  const { user } = useAuth();
  return (
    <RoleGuard allowedRoles={["admin"]}>
      {user?.companyId && <Broadcasts key={user.companyId} companyId={user.companyId} />}
    </RoleGuard>
  );
}

const labels = { in_progress: "Отправляется", completed: "Завершена", failed: "Ошибка отправки" };

function Broadcasts({ companyId }: { companyId: string }) {
  const storageKey = "tuss.broadcast." + companyId;
  const [id, setId] = useState(() =>
    typeof window === "undefined" ? null : localStorage.getItem(storageKey),
  );
  const [text, setText] = useState("");
  const [confirm, setConfirm] = useState(false);
  const input = useRef<HTMLTextAreaElement>(null);
  const [format, setFormat] = useState<Format>("plain");
  const preview = usePreview(text, "broadcast", confirm && format === "md1");
  const [requestKey, setRequestKey] = useState("");
  const cache = useQueryClient();
  const statusKey = (value: string | null) => ["broadcast", companyId, value];
  const status = useQuery({
    queryKey: statusKey(id),
    enabled: !!id,
    queryFn: () => broadcastsApi.get(id!),
    refetchInterval: (query) => (query.state.data?.status === "in_progress" ? 5000 : false),
  });
  const create = useMutation({
    mutationFn: () => broadcastsApi.create(text.trim(), requestKey, format),
    retry: false,
    onSuccess: (campaign) => {
      cache.setQueryData(statusKey(campaign.id), campaign);
      setId(campaign.id);
      setText("");
      setRequestKey("");
      setConfirm(false);
      localStorage.setItem(storageKey, campaign.id);
    },
  });
  const campaign = status.data;
  const length = Array.from(text).length;
  return (
    <Stack spacing={3} sx={{ maxWidth: 850, mx: "auto", pb: 5 }}>
      <Typography variant="h5" sx={{ fontWeight: 700 }}>
        Рассылки
      </Typography>
      <Paper variant="outlined" sx={{ p: 3 }}>
        <Stack spacing={2}>
          <Typography variant="h6">Новое сообщение</Typography>
          <Typography color="text.secondary">
            Сообщение получат все клиенты компании через Telegram. Перед запуском проверьте подключение бота в
            настройках.
          </Typography>
          <FormatTools
            input={input}
            value={text}
            change={(value) => {
              setText(value);
              setRequestKey("");
              create.reset();
            }}
            target="broadcast"
            format={format}
            setFormat={(value) => {
              setFormat(value);
              setRequestKey("");
            }}
          />
          <TextField
            inputRef={input}
            multiline
            minRows={5}
            label="Текст рассылки"
            value={text}
            error={length > 20000}
            onChange={(event) => {
              setText(event.target.value);
              setRequestKey("");
              create.reset();
            }}
          />
          <Button
            variant="contained"
            sx={{ alignSelf: "flex-end" }}
            disabled={
              (format === "md1" && unresolved(text)) ||
              !text.trim() ||
              length > 20000 ||
              create.isPending ||
              campaign?.status === "in_progress" ||
              status.isLoading
            }
            onClick={() => {
              if (!requestKey) setRequestKey(crypto.randomUUID());
              setConfirm(true);
            }}
          >
            Проверить рассылку
          </Button>
        </Stack>
      </Paper>
      {status.isError && (
        <Alert severity="warning" action={<Button onClick={() => status.refetch()}>Обновить</Button>}>
          Не удалось обновить статус рассылки.
        </Alert>
      )}
      {campaign && (
        <Paper variant="outlined" sx={{ p: 3 }}>
          <Stack spacing={2}>
            <Typography variant="h6">Последняя рассылка в этом браузере</Typography>
            <Typography
              sx={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere", maxHeight: 160, overflow: "auto" }}
            >
              <RichText text={campaign.messageText} entities={campaign.entities} />
            </Typography>
            <Typography>{labels[campaign.status]}</Typography>
            {campaign.status === "in_progress" && (
              <LinearProgress
                variant="determinate"
                value={
                  (100 * (campaign.sentCount + campaign.failedCount)) / Math.max(1, campaign.totalRecipients)
                }
              />
            )}
            <Typography>
              Получателей {campaign.totalRecipients} · Отправлено {campaign.sentCount} · Ошибок{" "}
              {campaign.failedCount}
            </Typography>
          </Stack>
        </Paper>
      )}
      <Dialog open={confirm} onClose={() => !create.isPending && setConfirm(false)} fullWidth>
        <DialogTitle>Отправить всем клиентам компании?</DialogTitle>
        <DialogContent>
          <Typography sx={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere", mb: 2 }}>
            {format === "plain" ? (
              text.trim()
            ) : preview?.data ? (
              <RichText {...preview.data} />
            ) : (
              (preview?.error ?? "Загрузка…")
            )}
          </Typography>
          <Alert severity="warning">После запуска отменить рассылку нельзя.</Alert>
          {create.isError && (
            <Alert severity="error">
              Запуск не подтверждён. Повторите запрос без изменения текста, чтобы избежать дубля.
            </Alert>
          )}
        </DialogContent>
        <DialogActions>
          <Button disabled={create.isPending} onClick={() => setConfirm(false)}>
            Отмена
          </Button>
          <Button
            variant="contained"
            disabled={create.isPending || (format === "md1" && !preview?.data)}
            onClick={() => create.mutate()}
          >
            {create.isError ? "Повторить запрос" : "Отправить всем"}
          </Button>
        </DialogActions>
      </Dialog>
    </Stack>
  );
}
