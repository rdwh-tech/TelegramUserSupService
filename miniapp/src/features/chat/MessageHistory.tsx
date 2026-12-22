import { useLayoutEffect, useRef } from "react";
import { Box, Stack, Typography } from "@mui/material";
import { M3Button } from "../../ui/M3Button";
import { RichText } from "../../ui/RichText";
import { LoadingState } from "../../ui/ScreenState";
import { AttachmentCard } from "../attachments/AttachmentCard";
import type { MiniappApi } from "../../api/miniapp";
import type { ChatHistory } from "./history";

interface MessageHistoryProps {
  history: ChatHistory;
  loading: boolean;
  onLoadOlder(): void;
  api?: Pick<MiniappApi, "miniDownload">;
  checkSession?(): boolean;
}

export function MessageHistory({ history, loading, onLoadOlder, api, checkSession }: MessageHistoryProps) {
  const list = useRef<HTMLDivElement>(null);
  const anchor = useRef<{ id: string; top: number; before: number | null } | null>(null);
  const previous = useRef({ loaded: false, last: null as string | null, atBottom: true });

  function loadOlder() {
    const container = list.current;
    if (!container) return;
    const top = container.getBoundingClientRect().top;
    const visible = [...container.querySelectorAll<HTMLElement>("[data-message-id]")]
      .find(element => element.getBoundingClientRect().bottom > top);
    anchor.current = visible ? { id: visible.dataset.messageId!, top: visible.getBoundingClientRect().top, before: history.before } : null;
    onLoadOlder();
  }

  useLayoutEffect(() => {
    const container = list.current;
    if (!container || !history.loaded) return;
    const last = history.items.at(-1)?.id ?? null;
    if (anchor.current && (anchor.current.before !== history.before || !history.hasOlder)) {
      const target = [...container.querySelectorAll<HTMLElement>("[data-message-id]")]
        .find(element => element.dataset.messageId === anchor.current?.id);
      if (target) container.scrollTop += target.getBoundingClientRect().top - anchor.current.top;
      anchor.current = null;
    } else if (!anchor.current && (!previous.current.loaded || (last !== previous.current.last && previous.current.atBottom))) {
      container.scrollTop = container.scrollHeight;
    }
    previous.current = { loaded: true, last, atBottom: container.scrollHeight - container.scrollTop - container.clientHeight < 16 };
  }, [history, loading]);

  return (
    <Box ref={list} role="log" aria-label="История сообщений" onScroll={() => {
      const container = list.current;
      if (container) previous.current.atBottom = container.scrollHeight - container.scrollTop - container.clientHeight < 16;
    }} sx={{ flex: 1, minHeight: 0, overflowY: "auto", overscrollBehaviorY: "contain", overflowAnchor: "none", px: 0.5 }}>
      {!history.loaded ? <LoadingState title="Загрузка истории…" /> : (
        <Stack>
          {history.hasOlder && <M3Button variant="outlined" size="small" disabled={loading} onClick={loadOlder} sx={{ alignSelf: "center", mb: 2 }}>Загрузить предыдущие сообщения</M3Button>}
          {history.items.length === 0 && <Typography color="text.secondary" sx={{ py: 3, textAlign: "center" }}>Сообщений пока нет</Typography>}
          {history.items.map(message => {
            const own = message.sender === "client";
            return (
              <Box key={message.id} data-message-id={message.id} sx={{ alignSelf: own ? "flex-end" : "flex-start", maxWidth: "85%", display: "flex", flexDirection: "column", alignItems: own ? "flex-end" : "flex-start", mb: 1.5 }}>
                <Typography variant="caption" sx={{ fontWeight: 700, color: "text.secondary", px: 1, mb: 0.25 }}>{own ? "Вы" : "Служба поддержки"}</Typography>
                <Box sx={{ p: 1.75, borderRadius: 2, borderTopRightRadius: own ? 0.5 : 2, borderTopLeftRadius: own ? 2 : 0.5,
                  bgcolor: own ? theme => theme.palette.mode === "dark" ? `${theme.palette.primary.main}33` : theme.palette.primary.light : "background.paper",
                  color: own ? theme => theme.palette.mode === "dark" ? "#FFFFFF" : "#001A41" : "text.primary",
                  border: own ? "none" : "1px solid", borderColor: "divider", boxShadow: own ? "0 1px 3px rgba(0, 0, 0, 0.08)" : "0 1px 3px rgba(0, 0, 0, 0.04)", overflowWrap: "anywhere" }}>
                  {message.attachments.map(file => api && checkSession ? <AttachmentCard key={file.id} file={file} api={api} checkSession={checkSession} own={own} /> : <Typography key={file.id} variant="body2">{file.fileName}</Typography>)}
                  {message.text && <Typography component="div" variant="body2"><RichText text={message.text} entities={message.entities} /></Typography>}
                  <Typography variant="caption" color="text.secondary" component="div" sx={{ textAlign: "right", mt: 0.5 }}>{new Date(message.createdAt).toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" })}</Typography>
                </Box>
              </Box>
            );
          })}
        </Stack>
      )}
    </Box>
  );
}
