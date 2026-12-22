import { useEffect, useRef, useState } from "react";
import { Alert, Box, Dialog, IconButton, Stack, Typography } from "@mui/material";
import type { MiniappApi } from "../../api/miniapp";
import type { ClientFile } from "../../api/types";
import { M3Button } from "../../ui/M3Button";
import { M3Icon } from "../../ui/M3Icon";
import { getDownloadName } from "./files";

export function DraftAttachment({ file, disabled, onRemove }: { file: File; disabled: boolean; onRemove(): void }) {
  const [url, setUrl] = useState<string | null>(null);
  useEffect(() => {
    if (!/\.(jpe?g|png|webp)$/i.test(file.name)) return;
    const local = URL.createObjectURL(file);
    setUrl(local);
    return () => URL.revokeObjectURL(local);
  }, [file]);
  return <Stack direction="row" spacing={1} sx={{ alignItems: "center", border: "1px solid", borderColor: "divider", borderRadius: 1.5, p: 1 }}>
    {url ? <Box component="img" src={url} alt={file.name} sx={{ width: 48, height: 48, objectFit: "cover", borderRadius: 1 }} /> : <M3Icon name="description" />}
    <Box sx={{ flex: 1, minWidth: 0 }}><Typography variant="body2" noWrap>{file.name}</Typography><Typography variant="caption" color="text.secondary">{(file.size / 1024 / 1024).toFixed(2)} МиБ</Typography></Box>
    <IconButton aria-label={`Убрать ${file.name}`} disabled={disabled} onClick={onRemove}><M3Icon name="close" /></IconButton>
  </Stack>;
}

export function AttachmentCard({ file, api, checkSession, own = false }: { file: ClientFile; api: Pick<MiniappApi, "miniDownload">; checkSession(): boolean; own?: boolean }) {
  const [preview, setPreview] = useState<{ url: string; name: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const pending = useRef<AbortController | null>(null);
  const photo = file.fileType === "photo";
  useEffect(() => () => pending.current?.abort(), []);
  useEffect(() => () => { if (preview) URL.revokeObjectURL(preview.url); }, [preview]);

  async function open(view: boolean) {
    if (pending.current || !checkSession()) return;
    const request = new AbortController();
    pending.current = request;
    setBusy(true);
    setError("");
    try {
      const result = await api.miniDownload(file.id, { signal: request.signal });
      if (request.signal.aborted || !checkSession()) return;
      const name = getDownloadName(result.contentDisposition, file.fileName);
      const rasterType = /\.(jpe?g|png|webp)$/i.exec(name)?.[1].toLowerCase();
      const blob = view && rasterType ? result.blob.slice(0, result.blob.size, `image/${rasterType === "jpg" ? "jpeg" : rasterType}`) : result.blob;
      const url = URL.createObjectURL(blob);
      if (view) {
        setPreview({ url, name });
      } else {
        const link = document.createElement("a");
        link.href = url;
        link.download = name;
        document.body.append(link);
        try { link.click(); } finally { link.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000); }
      }
    } catch {
      if (!request.signal.aborted && checkSession()) setError("Не удалось получить файл. Попробуйте ещё раз.");
    } finally {
      if (pending.current === request) pending.current = null;
      if (!request.signal.aborted) setBusy(false);
    }
  }
  return <Stack spacing={0.5} sx={{ mb: 0.75 }}>
    <Stack direction="row" spacing={1} sx={{ alignItems: "center", p: 1.25, borderRadius: 1.5, border: "1px solid", borderColor: "divider",
      bgcolor: theme => own ? (theme.palette.mode === "dark" ? "rgba(255, 255, 255, 0.15)" : "rgba(255, 255, 255, 0.6)") : (theme.palette.mode === "dark" ? "rgba(255, 255, 255, 0.08)" : "#F1F4FB") }}>
      <M3Icon name={photo ? "image" : "description"} size={24} />
      <Box sx={{ flex: 1, minWidth: 0 }}><Typography variant="body2" sx={{ fontWeight: 700 }} noWrap>{file.fileName}</Typography><Typography variant="caption" color="text.secondary">{(file.fileSizeBytes / 1024 / 1024).toFixed(2)} МиБ</Typography></Box>
      {photo && <IconButton aria-label={`Посмотреть ${file.fileName}`} disabled={busy} onClick={() => void open(true)}><M3Icon name="visibility" /></IconButton>}
      <IconButton aria-label={`Скачать ${file.fileName}`} disabled={busy} onClick={() => void open(false)}><M3Icon name="download" /></IconButton>
    </Stack>
    {busy && <Typography variant="caption">Загрузка файла…</Typography>}
    {error && <Alert severity="error">{error}</Alert>}
    {preview && <Dialog open onClose={() => setPreview(null)} aria-label="Просмотр изображения" maxWidth="lg" slotProps={{ paper: { sx: { bgcolor: "transparent", boxShadow: "none", overflow: "hidden", borderRadius: 2 } } }}>
      <Box sx={{ bgcolor: "rgba(0, 0, 0, 0.9)", p: 1.5 }}>
        <Stack direction="row" sx={{ alignItems: "center", justifyContent: "space-between" }}><Typography variant="caption" color="#FFFFFF">{preview.name}</Typography><M3Button color="inherit" sx={{ color: "#FFFFFF" }} onClick={() => setPreview(null)}>Закрыть</M3Button></Stack>
        <Box component="img" src={preview.url} alt={preview.name} sx={{ maxWidth: "90vw", maxHeight: "80vh", objectFit: "contain", display: "block", mx: "auto" }} />
      </Box>
    </Dialog>}
  </Stack>;
}
