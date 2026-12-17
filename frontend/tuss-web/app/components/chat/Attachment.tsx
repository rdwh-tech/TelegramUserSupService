import { useEffect, useState, type ReactNode } from "react";
import { apiClient } from "~/api/client";
import type { MessageAttachment } from "~/types/message";

// Browser image and link requests cannot add the API's Bearer header.
export function Attachment({ file, children }: {
  file: MessageAttachment;
  children: (url: string, download?: () => void) => ReactNode;
}) {
  const [preview, setPreview] = useState("");
  const [failed, setFailed] = useState(false);
  const protectedFile = file.fileUrl.startsWith("/api/attachments/");
  const path = `/attachments/${encodeURIComponent(file.id)}/file`;

  useEffect(() => {
    if (!protectedFile || file.fileType !== "photo") return;
    const controller = new AbortController();
    let url = "";
    apiClient.get<Blob>(path, { responseType: "blob", signal: controller.signal })
      .then(({ data }) => {
        if (controller.signal.aborted) return;
        url = URL.createObjectURL(data);
        setPreview(url);
      })
      .catch(() => { if (!controller.signal.aborted) setFailed(true); });
    return () => {
      controller.abort();
      if (url) URL.revokeObjectURL(url);
    };
  }, [path, protectedFile, file.fileType]);

  async function download() {
    try {
      const { data } = await apiClient.get<Blob>(path, { responseType: "blob" });
      const link = document.createElement("a");
      link.href = URL.createObjectURL(data);
      link.download = file.fileName;
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 30000);
      setFailed(false);
    } catch {
      setFailed(true);
    }
  }

  if (!protectedFile) return children(file.fileUrl);
  const error = failed && <span role="alert">Не удалось загрузить {file.fileName}</span>;
  if (file.fileType === "photo") return preview ? children(preview) : error || file.fileName;
  return <>{children("#", download)}{error}</>;
}
