import { useEffect, useRef, useState } from "react";
import { Card, Stack, Typography } from "@mui/material";
import type { MiniappApi } from "../../api/miniapp";
import { isRichText, type Announcement } from "../../api/types";
import { ApiError, recoveryDelay } from "../../api/errors";
import { M3Button } from "../../ui/M3Button";
import { EmptyState, ErrorState, LoadingState } from "../../ui/ScreenState";
import { RichText } from "../../ui/RichText";
import { HelpHeader } from "./HelpHeader";

const dateFormat = new Intl.DateTimeFormat("ru-RU", { dateStyle: "medium", timeStyle: "short" });

export function NewsScreen({ api, onBack }: { api: Pick<MiniappApi, "miniNews">; onBack(): void }) {
  const [items, setItems] = useState<Announcement[]>([]);
  const [cursor, setCursor] = useState<string | null | undefined>(undefined);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const loadNext = useRef<() => void>(() => {});

  useEffect(() => {
    const controller = new AbortController();
    let nextCursor: string | null | undefined;
    let pending = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let retryAt = 0;
    let failures = 0;

    async function load() {
      if (pending || nextCursor === null || controller.signal.aborted) return;
      pending = true;
      setLoading(true);
      setFailed(false);
      const delay = retryAt - Date.now();
      if (delay > 0) {
        timer = setTimeout(() => { pending = false; void load(); }, delay);
        return;
      }
      try {
        const result = await api.miniNews({ ...(nextCursor !== undefined && { cursor: nextCursor }), limit: 30 }, { signal: controller.signal });
        if (controller.signal.aborted) return;
        if (!Array.isArray(result.items) || !result.items.every((item) => item && typeof item.id === "string" && typeof item.publishedAt === "string" && isRichText(item.body)) ||
            (result.nextCursor !== null && typeof result.nextCursor !== "string")) throw new ApiError("UNEXPECTED_RESPONSE");
        setItems((previous) => [...previous, ...result.items]);
        nextCursor = result.nextCursor;
        setCursor(nextCursor);
        retryAt = 0;
        failures = 0;
      } catch (error) {
        if (controller.signal.aborted) return;
        if (error instanceof ApiError && error.status === 404) { onBack(); return; }
        if (error instanceof ApiError && (error.status === 429 || error.status === 503)) {
          retryAt = Date.now() + recoveryDelay(error, failures++);
        }
        setFailed(true);
      } finally {
        pending = false;
        if (!controller.signal.aborted) setLoading(false);
      }
    }
    setItems([]);
    setCursor(undefined);
    loadNext.current = () => void load();
    void load();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [api, onBack]);

  return (
    <Stack spacing={2}>
      <HelpHeader title="Объявления" onBack={onBack} />
      {items.map((item, index) => {
        const date = new Date(item.publishedAt);
        return (
          <Card key={`${item.id}-${index}`} elevation={0} sx={{ p: 2, borderRadius: 2, border: "1px solid", borderColor: "divider", boxShadow: "none" }}>
            <Stack spacing={1}>
              <Typography component="time" dateTime={item.publishedAt} variant="caption" color="text.secondary">{Number.isNaN(date.getTime()) ? item.publishedAt : dateFormat.format(date)}</Typography>
              <Typography component="div" variant="body2"><RichText {...item.body} /></Typography>
            </Stack>
          </Card>
        );
      })}
      {failed ? (
        <ErrorState title="Не удалось загрузить объявления" onRetry={() => loadNext.current()} />
      ) : loading ? (
        <LoadingState title="Загрузка объявлений…" />
      ) : cursor !== null ? (
        <M3Button variant="outlined" fullWidth onClick={() => loadNext.current()}>Загрузить ещё</M3Button>
      ) : items.length === 0 ? (
        <EmptyState title="Объявлений пока нет" icon="campaign" />
      ) : null}
    </Stack>
  );
}
