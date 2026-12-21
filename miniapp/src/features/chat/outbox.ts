import { validateFiles } from "../attachments/files";

export interface TextOperation {
  readonly idempotencyKey: string;
  readonly ticketId: string;
  readonly cycle: number;
  readonly text: string;
  readonly files?: readonly File[];
  readonly state: "sending" | "retry" | "rejected";
}

export function isValidMessageText(text: string): boolean {
  const length = Array.from(text).length;
  return length >= 1 && length <= 4000;
}

export function createTextOperation(ticketId: string, cycle: number, text: string): TextOperation {
  if (!isValidMessageText(text)) throw new Error("Invalid message text");
  return { idempotencyKey: crypto.randomUUID(), ticketId, cycle, text, state: "sending" };
}

export interface FileOperation extends TextOperation {
  readonly files: readonly File[];
}

export function createFileOperation(ticketId: string, cycle: number, files: readonly File[], text: string): FileOperation {
  const error = validateFiles(files);
  if (error || Array.from(text).length > 4000) throw new Error(error ?? "Invalid message text");
  return { idempotencyKey: crypto.randomUUID(), ticketId, cycle, text, files: Object.freeze([...files]), state: "sending" };
}
