import { useEffect, useState, type RefObject } from "react";
import { Button, Stack, Typography, Paper, Tooltip } from "@mui/material";
import { apiClient } from "~/api/client";
import { RichText, type Format, type FormattedText } from "./RichText";

type Target = "message" | "welcome" | "faq" | "broadcast";
interface Props {
  input: RefObject<HTMLTextAreaElement | null>;
  value: string;
  legacyPlain?: string;
  change: (source: string) => void;
  format: Format;
  setFormat?: (format: Format) => void;
  target: Target;
  template?: boolean;
}
const marks = [
  ["Ж", "Жирный", "**", "**"],
  ["К", "Курсив", "*", "*"],
  ["З", "Зачёркнутый", "~~", "~~"],
  ["<>", "Код", "`", "`"],
  ["{ }", "Блок кода", "\n```\n", "\n```\n"],
  ["Ссылка", "Ссылка", "[", "](https://example.org)"],
] as const;
const samples: Record<string, string> = {
  greeting: "Здравствуйте, Ира!",
  first_name: "Ира",
  company_name: "Пример",
  ticket_number: "1042",
};
export const escapeText = (text: string) => text.replace(/[\\*~`\[\](){}]/g, "\\$&");
export const unresolved = (s: string) => /(^|[^\\])(?:\\\\)*\{\{[^{}]*\}\}/.test(s);
export function usePreview(source: string, target: Target, enabled: boolean) {
  const [result, setResult] = useState<{ source: string; data?: FormattedText; error?: string }>();
  useEffect(() => {
    if (!enabled || !source.trim()) return;
    const controller = new AbortController();
    const timer = setTimeout(async () => {
      try {
        const { data } = await apiClient.post<FormattedText>(
          "/format/preview",
          { source, target },
          { signal: controller.signal },
        );
        if (!controller.signal.aborted) setResult({ source, data });
      } catch {
        if (!controller.signal.aborted)
          setResult({ source, error: "Предпросмотр недоступен. Проверьте разметку и ссылку." });
      }
    }, 300);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [enabled, source, target]);
  return result?.source === source ? result : undefined;
}

export function FormatTools({ input, value, legacyPlain, change, format, setFormat, target, template }: Props) {
  const [open, setOpen] = useState(false);
  const md = format === "md1";
  const source = template ? value.replace(/\{\{(\w+)\}\}/g, (token, key) => samples[key] ?? token) : value;
  const preview = usePreview(source, target, open && md);
  const limit = { message: 4000, welcome: 4000, faq: 10000, broadcast: 20000 }[target];
  const count = Array.from(value).length;

  function wrap(left: string, right: string) {
    const el = input.current;
    if (!el) return;
    const start = el.selectionStart,
      end = el.selectionEnd;
    const before = value.slice(0, start);
    const after = value.slice(end);
    const selected = value.slice(start, end);
    change(before + left + selected + right + after);
    requestAnimationFrame(() => {
      el.focus();
      el.setSelectionRange(start + left.length, start + left.length + selected.length);
    });
  }
  return (
    <Stack spacing={0.75}>
      <Stack
        direction="row"
        useFlexGap
        spacing={0.5}
        sx={{ flexWrap: "wrap", alignItems: "center", "& button": { minWidth: 30, textTransform: "none" } }}
      >
        {setFormat && (
          <Button
            size="small"
            variant={md ? "contained" : "outlined"}
            aria-pressed={md}
            onClick={() => {
              if (!md && value === legacyPlain) change(escapeText(value));
              setFormat(md ? "plain" : "md1");
            }}
          >
            Markdown
          </Button>
        )}
        {md &&
          marks.map(([label, title, left, right]) => (
            <Tooltip title={title} key={title}>
              <Button
                aria-label={title}
                size="small"
                sx={{
                  fontWeight: label === "Ж" ? 800 : 500,
                  fontStyle: label === "К" ? "italic" : "normal",
                  textDecoration: label === "З" ? "line-through" : "none",
                }}
                onClick={() => wrap(left, right)}
              >
                {label}
              </Button>
            </Tooltip>
          ))}
        <Button size="small" aria-expanded={open} onClick={() => setOpen(!open)}>
          {open ? "Скрыть" : "Предпросмотр"}
        </Button>
        <Typography variant="caption" color={count > limit ? "error" : "text.secondary"} sx={{ ml: "auto" }}>
          {count} / {limit}
        </Typography>
      </Stack>
      {template && (
        <Stack direction="row" sx={{ flexWrap: "wrap" }} useFlexGap spacing={0.5}>
          {Object.keys(samples).map((key) => (
            <Button size="small" key={key} onClick={() => wrap("{{" + key + "}}", "")}>
              {"{{" + key + "}}"}
            </Button>
          ))}
        </Stack>
      )}
      {md && !template && unresolved(value) && (
        <Typography color="error" variant="caption">
          Замените незаполненные переменные перед отправкой.
        </Typography>
      )}
      {open && (
        <Paper variant="outlined" sx={{ p: 1.5, maxHeight: 180, overflow: "auto" }} aria-live="polite">
          {template && <Typography variant="caption">Пример с тестовыми данными</Typography>}
          {!source.trim() ? (
            "Введите текст"
          ) : !md ? (
            <RichText text={source} />
          ) : preview?.data ? (
            <RichText {...preview.data} />
          ) : (
            (preview?.error ?? "Загрузка…")
          )}
        </Paper>
      )}
    </Stack>
  );
}
