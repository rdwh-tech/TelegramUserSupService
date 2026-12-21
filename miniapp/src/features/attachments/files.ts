export const FILE_ACCEPT = ".jpg,.jpeg,.png,.webp,.pdf,.docx,.txt,.zip";
const MAX_FILE_SIZE = 20 * 1024 * 1024;

export function validateFiles(files: readonly File[]): string | null {
  if (files.length < 1 || files.length > 5) return "Выберите от 1 до 5 файлов.";
  for (const file of files) {
    if (file.size === 0) return `Файл «${file.name}» пуст.`;
    if (file.size > MAX_FILE_SIZE) return `Файл «${file.name}» превышает 20 МиБ.`;
    if (!/\.(jpe?g|png|webp|pdf|docx|txt|zip)$/i.test(file.name)) return `Формат файла «${file.name}» не поддерживается.`;
  }
  return null;
}

function safeName(value: string): string {
  const name = (value.split(/[/\\]/).at(-1) ?? "").replace(/[\x00-\x1f\x7f<>:"|?*\u202a-\u202e\u2066-\u2069]/g, "_").trim().replace(/[. ]+$/, "");
  return name;
}

export function getDownloadName(contentDisposition: string | null, fallback: string): string {
  const header = contentDisposition ?? "";
  const extended = /(?:^|;)\s*filename\*\s*=\s*UTF-8'[^']*'([^;]+)/i.exec(header);
  if (extended) {
    try {
      const decoded = safeName(decodeURIComponent(extended[1].trim()));
      if (decoded) return decoded;
    } catch { /* Fall back to the ordinary filename. */ }
  }
  const ordinary = /(?:^|;)\s*filename\s*=\s*(?:"((?:\\.|[^"])*)"|([^;]*))/i.exec(header);
  const name = ordinary ? safeName(ordinary[1]?.replace(/\\(["\\])/g, "$1") ?? ordinary[2]) : "";
  return name || safeName(fallback) || "file";
}
