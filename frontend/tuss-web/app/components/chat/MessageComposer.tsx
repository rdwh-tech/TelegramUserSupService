import { type Format } from "~/components/shared/RichText";
import { FormatTools, escapeText, unresolved } from "~/components/shared/FormatTools";
// app/components/chat/MessageComposer.tsx
import React, { useState, useRef } from "react";
import { TemplatePicker } from "./TemplatePicker";
import {
  Button,
  Box,
  TextField,
  IconButton,
  Stack,
  Chip,
  Tooltip,
  Alert,
  CircularProgress,
} from "@mui/material";
import { M3Icon } from "~/components/ui/M3Icon";

export interface MessageComposerProps {
  ticketId?: string;
  refreshTicket?: () => void;
  onSendMessage: (text: string, files: File[], format?: Format) => Promise<void>;
  disabled?: boolean;
  isSending?: boolean;
  placeholder?: string;
}

const MAX_FILE_SIZE_BYTES = 20 * 1024 * 1024; // 20 МБ (SRS FR-WEB-11)
const ALLOWED_EXTENSIONS = ".jpg,.jpeg,.png,.webp,.pdf,.docx,.txt,.zip";

export const MessageComposer: React.FC<MessageComposerProps> = ({
  ticketId,
  refreshTicket,
  onSendMessage,
  disabled = false,
  isSending = false,
  placeholder = "Напишите ответ клиенту... (Enter для отправки, Shift + Enter для новой строки)",
}) => {
  const input = useRef<HTMLTextAreaElement>(null);
  const [format, setFormat] = useState<Format>("plain");
  const [text, setText] = useState("");
  const [attachedFiles, setAttachedFiles] = useState<File[]>([]);
  const [fileError, setFileError] = useState<string | null>(null);

  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const [selection, select] = useState<[number, number]>();
  function insert(source: string, missing: string[]) {
    if (!selection) return;
    const [start, end] = selection;
    const convert = (part: string) => (format === "plain" ? escapeText(part) : part);
    const before = convert(text.slice(0, start));
    setText(before + source + convert(text.slice(end)));
    setFormat("md1");
    const token = missing.length ? "{{" + missing[0] + "}}" : "";
    const offset = before.length + (token ? source.indexOf(token) : source.length);
    requestAnimationFrame(() => {
      input.current?.focus();
      input.current?.setSelectionRange(offset, offset + token.length);
    });
  }
  const canSend =
    Array.from(text).length <= 4000 &&
    !(format === "md1" && unresolved(text)) &&
    (text.trim().length > 0 || attachedFiles.length > 0) &&
    !disabled &&
    !isSending;

  const handleSend = async () => {
    if (!canSend) return;

    const currentText = text;
    const currentFiles = [...attachedFiles];
    setFileError(null);

    try {
      if (format === "plain") await onSendMessage(currentText, currentFiles);
      else await onSendMessage(currentText, currentFiles, format);
      // Очищаем поле только при успешной отправке
      setText("");
      setAttachedFiles([]);
      if (fileInputRef.current) {
        fileInputRef.current.value = "";
      }
    } catch (err: any) {
      setFileError(
        err?.response?.data?.error?.code === "UNSAFE_LINK"
          ? "Допустимы только ссылки HTTP и HTTPS."
          : "Сообщение не отправлено. Проверьте текст и повторите попытку.",
      );
      // Текст и вложения сохраняются в форме при сетевом сбое (FR-WEB-11)
    }
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      handleSend();
    }
  };

  const handleFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const files = e.target.files;
    if (!files || files.length === 0) return;

    const newFiles: File[] = [];
    let oversizedFileName: string | null = null;

    for (let i = 0; i < files.length; i++) {
      const file = files[i];
      if (file.size > MAX_FILE_SIZE_BYTES) {
        oversizedFileName = file.name;
        break;
      }
      newFiles.push(file);
    }

    if (oversizedFileName) {
      setFileError(`Файл «${oversizedFileName}» слишком большой. Максимальный размер вложения — 20 МБ.`);
    } else {
      setFileError(null);
      setAttachedFiles((prev) => [...prev, ...newFiles]);
    }

    // Сбрасываем значение input, чтобы можно было выбрать тот же файл снова
    if (fileInputRef.current) {
      fileInputRef.current.value = "";
    }
  };

  const handleRemoveFile = (index: number) => {
    setAttachedFiles((prev) => prev.filter((_, i) => i !== index));
  };

  return (
    <Box
      data-testid="message-composer"
      sx={{
        p: 2,
        borderTop: "1px solid",
        borderColor: "divider",
        bgcolor: "background.paper",
      }}
    >
      {!disabled && !isSending && (
        <Box sx={{ mb: 1 }}>
          {ticketId && (
            <Button
              size="small"
              onClick={() =>
                select([
                  input.current?.selectionStart ?? text.length,
                  input.current?.selectionEnd ?? text.length,
                ])
              }
            >
              Шаблоны
            </Button>
          )}
          {ticketId && selection && (
            <TemplatePicker
              ticketId={ticketId}
              close={() => select(undefined)}
              insert={insert}
              refresh={refreshTicket}
            />
          )}
          <FormatTools
            input={input}
            value={text}
            change={setText}
            target="message"
            format={format}
            setFormat={format === "md1" && unresolved(text) ? undefined : setFormat}
          />
        </Box>
      )}
      {fileError && (
        <Alert severity="warning" onClose={() => setFileError(null)} sx={{ mb: 1.5, borderRadius: 1.5 }}>
          {fileError}
        </Alert>
      )}

      {/* Список прикрепленных файлов (чипы) */}
      {attachedFiles.length > 0 && (
        <Stack direction="row" spacing={1} sx={{ mb: 1.5, flexWrap: "wrap", gap: 1 }}>
          {attachedFiles.map((file, idx) => (
            <Chip
              key={idx}
              label={`${file.name} (${(file.size / (1024 * 1024)).toFixed(1)} МБ)`}
              size="small"
              onDelete={() => handleRemoveFile(idx)}
              icon={
                file.type.startsWith("image/") ? (
                  <M3Icon name="image" size={16} />
                ) : (
                  <M3Icon name="description" size={16} />
                )
              }
              sx={{
                bgcolor: (theme) => (theme.palette.mode === "dark" ? "rgba(255, 255, 255, 0.08)" : "#F1F4FB"),
                borderRadius: 1,
              }}
            />
          ))}
        </Stack>
      )}

      {/* Скрытый input для выбора файлов */}
      <input
        type="file"
        ref={fileInputRef}
        onChange={handleFileChange}
        multiple
        accept={ALLOWED_EXTENSIONS}
        style={{ display: "none" }}
        data-testid="file-upload-input"
      />

      <Stack direction="row" spacing={1.5} sx={{ alignItems: "flex-end" }}>
        {/* Кнопка скрепки для вложений */}
        <Tooltip title="Прикрепить файл или скриншот (до 20 МБ)" arrow>
          <span>
            <IconButton
              onClick={() => fileInputRef.current?.click()}
              disabled={disabled || isSending}
              color="primary"
              data-testid="attach-file-button"
              sx={{
                p: 1.25,
                bgcolor: (theme) => (theme.palette.mode === "dark" ? "rgba(255, 255, 255, 0.05)" : "#F8F9FE"),
                border: "1px solid",
                borderColor: "divider",
                color: (theme) => (theme.palette.mode === "dark" ? "text.primary" : "primary.main"),
                "&:hover": {
                  bgcolor: (theme) =>
                    theme.palette.mode === "dark" ? "rgba(255, 255, 255, 0.1)" : "#E7EDFA",
                },
              }}
            >
              <M3Icon name="attach_file" size={20} />
            </IconButton>
          </span>
        </Tooltip>

        {/* Текстовое поле ввода */}
        <TextField
          inputRef={input}
          fullWidth
          multiline
          minRows={1}
          maxRows={5}
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={handleKeyDown}
          disabled={disabled || isSending}
          placeholder={disabled ? "Диалог закрыт или доступен только для чтения" : placeholder}
          variant="outlined"
          size="small"
          slotProps={{
            htmlInput: {
              "data-testid": "message-input-textarea",
            },
          }}
          sx={{
            "& .MuiOutlinedInput-root": {
              borderRadius: 1.5,
              bgcolor: (theme) =>
                disabled
                  ? theme.palette.mode === "dark"
                    ? "rgba(255, 255, 255, 0.04)"
                    : "#F8F9FE"
                  : theme.palette.mode === "dark"
                    ? "rgba(255, 255, 255, 0.07)"
                    : "#FAFAFD",
              fontSize: "0.9375rem",
              "& fieldset": {
                borderColor: (theme) =>
                  theme.palette.mode === "dark" ? "rgba(255, 255, 255, 0.15)" : "divider",
              },
              "&:hover fieldset": {
                borderColor: "primary.main",
              },
              "&.Mui-focused fieldset": {
                borderColor: "primary.main",
              },
            },
          }}
        />

        {/* Кнопка отправки сообщения */}
        <Tooltip title={canSend ? "Отправить (Enter)" : "Введите текст или прикрепите файл"} arrow>
          <span>
            <IconButton
              onClick={handleSend}
              disabled={!canSend}
              color="primary"
              data-testid="send-message-button"
              sx={{
                p: 1.25,
                bgcolor: canSend
                  ? "primary.main"
                  : (theme) => (theme.palette.mode === "dark" ? "rgba(255, 255, 255, 0.08)" : "#E2E2E6"),
                color: canSend
                  ? "#FFFFFF"
                  : (theme) => (theme.palette.mode === "dark" ? "rgba(255, 255, 255, 0.35)" : "#74777F"),
                "&:hover": {
                  bgcolor: canSend
                    ? "primary.dark"
                    : (theme) => (theme.palette.mode === "dark" ? "rgba(255, 255, 255, 0.08)" : "#E2E2E6"),
                },
                "&.Mui-disabled": {
                  bgcolor: (theme) =>
                    theme.palette.mode === "dark" ? "rgba(255, 255, 255, 0.06)" : "#E2E2E6",
                  color: (theme) => (theme.palette.mode === "dark" ? "rgba(255, 255, 255, 0.25)" : "#A0A2AA"),
                },
              }}
            >
              {isSending ? (
                <CircularProgress size={20} color="inherit" thickness={5} />
              ) : (
                <M3Icon name="send" size={20} />
              )}
            </IconButton>
          </span>
        </Tooltip>
      </Stack>
    </Box>
  );
};
