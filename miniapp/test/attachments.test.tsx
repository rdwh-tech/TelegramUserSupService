import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ApiError } from "../src/api/errors";
import type { MiniappApi } from "../src/api/miniapp";
import type { ClientFile, ClientMessage, ClientTicket } from "../src/api/types";
import { AttachmentCard } from "../src/features/attachments/AttachmentCard";
import { MessageComposer } from "../src/features/chat/MessageComposer";

const ticket: ClientTicket = { id: "ticket", ticketNumber: 1, status: "new", level: "l1", cycle: 1, assigned: false, canRate: false, canReopen: false, createdAt: "2026-12-19T10:00:00Z" };
const photo: ClientFile = { id: "attachment", fileName: "photo.png", fileSizeBytes: 4, fileType: "photo", mimeType: "image/png" };
const sent: ClientMessage = { id: "sent", ticketId: ticket.id, seq: 1, sender: "client", text: "", entities: [], attachments: [photo], createdAt: ticket.createdAt };

afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

it("sends files without text, shows progress and repeats the unchanged operation", async () => {
  const miniSend = vi.fn<MiniappApi["miniSend"]>();
  let reject!: (error: unknown) => void;
  miniSend.mockImplementationOnce(() => new Promise((_, fail) => { reject = fail; })).mockResolvedValueOnce(sent);
  const onSent = vi.fn();
  render(<MessageComposer api={{ miniSend }} ticket={ticket} ready checkSession={() => true} onSent={onSent} onRefresh={vi.fn()} onBack={vi.fn()} />);
  const first = new File(["first"], "first.txt");
  const second = new File(["second"], "second.pdf");
  fireEvent.change(screen.getByLabelText("Выбрать файлы"), { target: { files: [first, second] } });
  expect(miniSend).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Отправить" }));
  expect(miniSend.mock.calls[0][1]).toEqual({ cycle: 1, files: [first, second] });
  act(() => miniSend.mock.calls[0][2].onUploadProgress?.(30, 60));
  expect(screen.getByRole("progressbar", { name: "Прогресс загрузки файлов" }).getAttribute("aria-valuenow")).toBe("50");
  await act(async () => reject(new ApiError("NETWORK_ERROR")));
  expect((screen.getByRole("button", { name: "Убрать first.txt" }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "Повторить отправку" }));
  await waitFor(() => expect(onSent).toHaveBeenCalledWith(sent));
  expect(miniSend.mock.calls[1][1]).toEqual(miniSend.mock.calls[0][1]);
  expect(miniSend.mock.calls[1][2].idempotencyKey).toBe(miniSend.mock.calls[0][2].idempotencyKey);
  expect(screen.queryByText("first.txt")).toBeNull();
});

it("downloads an image through the API and revokes its preview URL when closed", async () => {
  const createObjectURL = vi.fn(() => "blob:preview");
  const revokeObjectURL = vi.fn();
  vi.stubGlobal("URL", Object.assign(class extends URL {}, { createObjectURL, revokeObjectURL }));
  const miniDownload = vi.fn<MiniappApi["miniDownload"]>().mockResolvedValue({ blob: new Blob(["data"]), contentDisposition: 'attachment; filename="photo.png"' });
  render(<AttachmentCard file={photo} api={{ miniDownload }} checkSession={() => true} />);
  fireEvent.click(screen.getByRole("button", { name: "Посмотреть photo.png" }));
  expect(await screen.findByRole("img", { name: "photo.png" })).toBeTruthy();
  expect(miniDownload).toHaveBeenCalledWith(photo.id, { signal: expect.any(AbortSignal) });
  expect(createObjectURL).toHaveBeenCalledOnce();
  fireEvent.click(screen.getByRole("button", { name: "Закрыть" }));
  expect(revokeObjectURL).toHaveBeenCalledWith("blob:preview");
});

it("keeps rejected files editable and creates a new key after correction", async () => {
  const miniSend = vi.fn<MiniappApi["miniSend"]>().mockRejectedValueOnce(new ApiError("HTTP_413", 413)).mockResolvedValueOnce(sent);
  const onSent = vi.fn();
  render(<MessageComposer api={{ miniSend }} ticket={ticket} ready checkSession={() => true} onSent={onSent} onRefresh={vi.fn()} onBack={vi.fn()} />);
  const input = screen.getByLabelText("Выбрать файлы");
  fireEvent.change(input, { target: { files: [new File(["x"], "invalid.exe")] } });
  expect(screen.getByText(/не поддерживается/)).toBeTruthy();
  expect((screen.getByRole("button", { name: "Отправить" }) as HTMLButtonElement).disabled).toBe(true);
  const first = new File(["first"], "first.txt");
  const second = new File(["second"], "second.pdf");
  fireEvent.change(input, { target: { files: [first, second] } });
  fireEvent.click(screen.getByRole("button", { name: "Отправить" }));
  await screen.findByText("Проверьте размер и формат прикреплённых файлов.");
  fireEvent.click(screen.getByRole("button", { name: "Убрать first.txt" }));
  fireEvent.click(screen.getByRole("button", { name: "Отправить" }));
  await waitFor(() => expect(onSent).toHaveBeenCalledWith(sent));
  expect(miniSend.mock.calls[1][1]).toEqual({ cycle: 1, files: [second] });
  expect(miniSend.mock.calls[1][2].idempotencyKey).not.toBe(miniSend.mock.calls[0][2].idempotencyKey);
});
