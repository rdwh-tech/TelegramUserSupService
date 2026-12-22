import { useEffect, useRef, useState } from "react";
import { Alert, LinearProgress, Stack, TextField, Typography } from "@mui/material";
import { ApiError, recoveryDelay } from "../../api/errors";
import type { MiniappApi } from "../../api/miniapp";
import type { ClientMessage, ClientTicket } from "../../api/types";
import { M3Button } from "../../ui/M3Button";
import { createFileOperation, createTextOperation, isValidMessageText, type TextOperation } from "./outbox";
import { FILE_ACCEPT, validateFiles } from "../attachments/files";
import { DraftAttachment } from "../attachments/AttachmentCard";
import { validateMessage } from "./sync";

interface MessageComposerProps {
  api: Pick<MiniappApi, "miniSend">;
  ticket: ClientTicket;
  ready: boolean;
  checkSession(): boolean;
  onSent(message: ClientMessage): void;
  onRefresh(): void;
  onBack(): void;
}

export function MessageComposer({ api, ticket, ready, checkSession, onSent, onRefresh, onBack }: MessageComposerProps) {
  const [text, setText] = useState("");
  const [draftCycle, setDraftCycle] = useState(ticket.cycle);
  const [operation, setOperation] = useState<TextOperation | null>(null);
  const [files, setFiles] = useState<readonly File[]>([]);
  const [fileError, setFileError] = useState("");
  const [progress, setProgress] = useState<number | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const [errorText, setErrorText] = useState("");
  const [waiting, setWaiting] = useState(false);
  const pending = useRef<AbortController | null>(null);
  const failures = useRef(0);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  useEffect(() => () => {
    pending.current?.abort();
    clearTimeout(timer.current);
  }, []);

  const closed = ticket.status === "closed";
  const busy = operation?.state === "sending";
  const stale = (operation !== null && operation.cycle !== ticket.cycle) || ((text.length > 0 || files.length > 0) && draftCycle !== ticket.cycle);
  const retry = operation?.state === "retry" && !stale;
  const rejected = operation?.state === "rejected";
  const locked = busy || retry || stale;
  const invalid = Array.from(text).length > 4000;
  const canSend = !invalid && (files.length > 0 || isValidMessageText(text));

  function updateFiles(next: readonly File[]) {
    const error = next.length ? validateFiles(next) : null;
    setFileError(error ?? "");
    if (error) return;
    if (!text && files.length === 0) setDraftCycle(ticket.cycle);
    setFiles(next);
    if (rejected) { setOperation(null); setErrorText(""); failures.current = 0; }
  }

  async function send() {
    if (pending.current || waiting || closed || stale || rejected || !ready || !checkSession() || !canSend) return;
    const next = retry ? { ...operation, state: "sending" as const } : files.length ? createFileOperation(ticket.id, ticket.cycle, files, text) : createTextOperation(ticket.id, ticket.cycle, text);
    const attachments = next.files;
    const request = new AbortController();
    pending.current = request;
    setOperation(next);
    setErrorText("");
    setFileError("");
    setProgress(null);
    try {
      const payload = attachments ? { cycle: next.cycle, files: attachments, ...(next.text ? { text: next.text } : {}) } : { cycle: next.cycle, text: next.text };
      const message = await api.miniSend(next.ticketId, payload, {
        idempotencyKey: next.idempotencyKey, signal: request.signal,
        ...(attachments ? { onUploadProgress: (loaded: number, total: number | null) => {
          if (!request.signal.aborted && pending.current === request) setProgress(total && total > 0 ? Math.min(100, Math.round(loaded / total * 100)) : null);
        } } : {}),
      });
      if (request.signal.aborted || !checkSession()) return;
      validateMessage(message, next.ticketId);
      if (message.sender !== "client") throw new ApiError("UNEXPECTED_RESPONSE");
      onSent(message);
      if (ticket.status === "waiting_client") onRefresh();
      setText("");
      setFiles([]);
      setOperation(null);
      failures.current = 0;
    } catch (error) {
      if (request.signal.aborted || !checkSession()) return;
      if (error instanceof ApiError && [401, 403, 404].includes(error.status)) {
        onBack();
        return;
      }
      if (error instanceof ApiError && ["STALE_CYCLE", "TICKET_CLOSED"].includes(error.code)) {
        setOperation({ ...next, state: "rejected" });
        setErrorText("Состояние обращения изменилось. Черновик сохранён.");
        onRefresh();
      } else if (error instanceof ApiError && error.status >= 400 && error.status < 500 && error.status !== 429) {
        setOperation({ ...next, state: "rejected" });
        setErrorText(attachments ? "Сообщение отклонено. Проверьте текст и вложения." : error.code === "IDEMPOTENCY_MISMATCH" ? "Повтор остановлен. Проверьте и исправьте текст сообщения." : "Сообщение отклонено. Проверьте и исправьте текст.");
        if (attachments && [413, 422].includes(error.status)) setFileError("Проверьте размер и формат прикреплённых файлов.");
      } else {
        setOperation({ ...next, state: "retry" });
        setErrorText("Не удалось подтвердить отправку. Повторите отправку сообщения.");
        if (error instanceof ApiError && [429, 503].includes(error.status)) {
          setWaiting(true);
          timer.current = setTimeout(() => setWaiting(false), recoveryDelay(error, failures.current++));
        }
      }
    } finally {
      if (pending.current === request) pending.current = null;
    }
  }

  if (closed && !text && !files.length) return null;
  return (
    <Stack spacing={1} sx={{ flexShrink: 0, maxHeight: "50%", overflowY: "auto" }}>
      {errorText && <Alert severity="error">{errorText}</Alert>}
      {fileError && <Alert severity="error">{fileError}</Alert>}
      {files.map((file, index) => <DraftAttachment key={index + ":" + file.name} file={file} disabled={locked || closed} onRemove={() => updateFiles(files.filter((_, position) => position !== index))} />)}
      {!closed && <>
        <input ref={fileInput} type="file" multiple accept={FILE_ACCEPT} hidden aria-label="Выбрать файлы" disabled={locked} onChange={event => {
          const selected = Array.from(event.target.files ?? []);
          if (selected.length) updateFiles([...files, ...selected]);
          event.target.value = "";
        }} />
        <M3Button variant="outlined" disabled={locked || files.length >= 5} onClick={() => fileInput.current?.click()}>Прикрепить файлы ({files.length}/5)</M3Button>
      </>}
      {busy && files.length > 0 && <>
        <LinearProgress variant={progress === null ? "indeterminate" : "determinate"} value={progress ?? 0} aria-label="Прогресс загрузки файлов" />
        <Typography variant="caption">{progress === null ? "Загрузка файлов…" : `Загрузка файлов: ${progress}%`}</Typography>
      </>}
      {stale && <Alert severity="warning">Начался новый цикл обращения. Подтвердите использование черновика.</Alert>}
      <TextField
        label="Сообщение" multiline minRows={2} maxRows={4} fullWidth value={text}
        disabled={locked || closed} error={invalid || rejected}
        helperText={invalid ? "Максимум 4000 знаков" : `${Array.from(text).length} / 4000`}
        onChange={event => {
          if (!text && files.length === 0) setDraftCycle(ticket.cycle);
          setText(event.target.value);
          if (rejected) setFileError("");
          if (rejected) { setOperation(null); setErrorText(""); failures.current = 0; }
        }}
      />
      {!closed && stale && !busy ? (
        <M3Button variant="outlined" disabled={!ready || waiting} onClick={() => { setDraftCycle(ticket.cycle); setOperation(null); setErrorText(""); failures.current = 0; }}>Использовать черновик</M3Button>
      ) : (
        <M3Button variant="contained" fullWidth isLoading={busy} disabled={closed || !ready || waiting || rejected || !canSend} onClick={() => void send()}>
          {retry ? "Повторить отправку" : "Отправить"}
        </M3Button>
      )}
    </Stack>
  );
}
