import { useEffect, useRef, useState } from "react";
import { Card, Stack, Typography } from "@mui/material";
import type { MiniappApi } from "../../api/miniapp";
import { isRichText, type FAQItem } from "../../api/types";
import { ApiError, recoveryDelay } from "../../api/errors";
import { EmptyState, ErrorState, LoadingState } from "../../ui/ScreenState";
import { RichText } from "../../ui/RichText";
import { HelpHeader } from "./HelpHeader";

export function FaqScreen({ api, onBack }: { api: Pick<MiniappApi, "miniFAQ">; onBack(): void }) {
  const [items, setItems] = useState<FAQItem[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const retryAt = useRef(0);
  const failures = useRef(0);

  useEffect(() => {
    const controller = new AbortController();
    const delay = Math.max(0, retryAt.current - Date.now());
    let timer: ReturnType<typeof setTimeout> | undefined;
    async function load() {
      try {
        const result = await api.miniFAQ({ signal: controller.signal });
        if (controller.signal.aborted) return;
        if (!Array.isArray(result) || !result.every((item) => item && typeof item.id === "string" && typeof item.question === "string" && isRichText(item.answer))) throw new ApiError("UNEXPECTED_RESPONSE");
        setItems(result);
        failures.current = 0;
        retryAt.current = 0;
      } catch (error) {
        if (controller.signal.aborted) return;
        if (error instanceof ApiError && error.status === 404) { onBack(); return; }
        if (error instanceof ApiError && (error.status === 429 || error.status === 503)) {
          retryAt.current = Date.now() + recoveryDelay(error, failures.current++);
        }
        setFailed(true);
      }
    }
    if (delay > 0) timer = setTimeout(() => void load(), delay);
    else void load();
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [api, attempt, onBack]);

  return (
    <Stack spacing={2}>
      <HelpHeader title="Справка" onBack={onBack} />
      {failed ? (
        <ErrorState title="Не удалось загрузить справку" onRetry={() => { setFailed(false); setAttempt((value) => value + 1); }} />
      ) : items === null ? (
        <LoadingState title="Загрузка справки…" />
      ) : items.length === 0 ? (
        <EmptyState title="Частых вопросов пока нет" icon="help" />
      ) : (
        <Stack spacing={1.5}>
          {items.map((item) => (
            <Card key={item.id} elevation={0} sx={{ p: 2, borderRadius: 2, border: "1px solid", borderColor: "divider", boxShadow: "none" }}>
              <Typography variant="subtitle1" component="h2" sx={{ fontWeight: 600, overflowWrap: "anywhere", mb: 1 }}>{item.question}</Typography>
              <Typography component="div" variant="body2"><RichText {...item.answer} /></Typography>
            </Card>
          ))}
        </Stack>
      )}
    </Stack>
  );
}
