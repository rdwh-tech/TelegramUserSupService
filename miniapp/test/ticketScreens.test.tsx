import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../src/api/errors";
import type { MiniappApi } from "../src/api/miniapp";
import type { ClientMessage, ClientTicket, HomeResponse } from "../src/api/types";
import { TicketScreen } from "../src/features/tickets/TicketScreen";
import { CreateTicketScreen } from "../src/features/tickets/CreateTicketScreen";

const ticket: ClientTicket = {
  id: "00000004-0000-4000-8000-000000000001", ticketNumber: 1042,
  status: "new", level: "l1", assigned: false, cycle: 1,
  canRate: false, canReopen: false, createdAt: "2026-12-19T10:00:00Z",
};
const home: HomeResponse = { companyName: "Компания", welcome: { text: "Привет", entities: [] }, active: null, lastClosed: null, pendingRatingId: null };

afterEach(() => { cleanup(); vi.useRealTimers(); });

function setupTicket(result: ClientTicket = ticket) {
  const api = { miniRate: vi.fn<MiniappApi["miniRate"]>(), miniReopen: vi.fn<MiniappApi["miniReopen"]>(), miniDownload: vi.fn<MiniappApi["miniDownload"]>(), miniSend: vi.fn<MiniappApi["miniSend"]>(), miniHome: vi.fn<MiniappApi["miniHome"]>(async () => home), miniTicket: vi.fn<MiniappApi["miniTicket"]>(async () => result), miniMessages: vi.fn<MiniappApi["miniMessages"]>(async () => ({ ticket: result, items: [], hasOlder: false, hasNewer: false })) };
  const onBack = vi.fn();
  const checkSession = () => true;
  const view = render(<TicketScreen api={api} ticketId={ticket.id} onBack={onBack} checkSession={checkSession} />);
  return { api, onBack, view };
}

function setupCreate() {
  const api = { miniHome: vi.fn<MiniappApi["miniHome"]>(async () => home), miniCreate: vi.fn<MiniappApi["miniCreate"]>(async () => ticket) };
  const onOpenTicket = vi.fn();
  const onBack = vi.fn();
  render(<CreateTicketScreen api={api} onOpenTicket={onOpenTicket} onBack={onBack} />);
  return { api, onOpenTicket, onBack };
}

describe("Ticket screen", () => {
  it("loads home first and separately opens a closed ticket", async () => {
    const { api } = setupTicket({ ...ticket, status: "closed", canRate: true });
    expect(await screen.findByText("Обращение закрыто")).toBeTruthy();
    expect(api.miniHome.mock.invocationCallOrder[0]).toBeLessThan(api.miniTicket.mock.invocationCallOrder[0]);
    expect(api.miniTicket).toHaveBeenCalledWith(ticket.id, expect.objectContaining({ signal: expect.any(AbortSignal) }));
  });

  it("refreshes the status when only assignment changes", async () => {
    const assigned = { ...ticket, status: "in_progress", level: "l2", assigned: true } as const;
    const { api } = setupTicket(assigned);
    await screen.findByText("Старший специалист подключён");
    api.miniMessages.mockResolvedValue({ ticket: { ...assigned, assigned: false }, items: [], hasOlder: false, hasNewer: false });
    act(() => window.dispatchEvent(new Event("focus")));
    expect(await screen.findByText("Ожидаем старшего специалиста")).toBeTruthy();
  });

  it("pauses ticket polling in the background and refreshes on return", async () => {
    vi.useFakeTimers();
    const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(false);
    try {
      const { api, view } = setupTicket();
      await act(async () => { await Promise.resolve(); });
      expect(api.miniMessages).toHaveBeenCalledOnce();
      await act(async () => { await vi.advanceTimersByTimeAsync(4_000); });
      expect(api.miniMessages).toHaveBeenCalledTimes(2);
      hidden.mockReturnValue(true);
      act(() => document.dispatchEvent(new Event("visibilitychange")));
      await act(async () => { await vi.advanceTimersByTimeAsync(12_000); });
      expect(api.miniMessages).toHaveBeenCalledTimes(2);
      hidden.mockReturnValue(false);
      await act(async () => document.dispatchEvent(new Event("visibilitychange")));
      expect(api.miniMessages).toHaveBeenCalledTimes(3);
      view.unmount();
      await act(async () => { await vi.advanceTimersByTimeAsync(12_000); });
      expect(api.miniMessages).toHaveBeenCalledTimes(3);
    } finally { hidden.mockRestore(); }
  });

  it("returns home without displaying previously loaded data after access is denied", async () => {
    const { api, onBack } = setupTicket();
    await screen.findByText("Ожидаем оператора, можно дополнить обращение");
    api.miniMessages.mockRejectedValue(new ApiError("NOT_FOUND", 404));
    act(() => window.dispatchEvent(new Event("focus")));
    await waitFor(() => expect(onBack).toHaveBeenCalledOnce());
    expect(screen.queryByText("Ожидаем оператора, можно дополнить обращение")).toBeNull();
  });
});

describe("Text message sending", () => {
  const sent: ClientMessage = { id: "sent", ticketId: ticket.id, seq: 2, sender: "client", text: "Привет", entities: [], attachments: [], createdAt: ticket.createdAt };

  it("sends only on click, prevents double sends and merges POST with subsequent GET", async () => {
    const { api } = setupTicket();
    let finish!: (message: ClientMessage) => void;
    api.miniSend.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
    const input = await screen.findByRole("textbox", { name: "Сообщение" });
    fireEvent.change(input, { target: { value: sent.text } });
    expect(api.miniSend).not.toHaveBeenCalled();
    const button = screen.getByRole("button", { name: "Отправить" });
    await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(button);
    fireEvent.click(button);
    expect(api.miniSend).toHaveBeenCalledOnce();
    await act(async () => finish(sent));
    expect(await screen.findByText(sent.text)).toBeTruthy();
    expect((input as HTMLTextAreaElement).value).toBe("");
    const earlier = { ...sent, id: "earlier", seq: 1, text: "Раньше", sender: "operator" as const };
    api.miniMessages.mockResolvedValue({ ticket, items: [earlier, sent], hasOlder: false, hasNewer: false });
    await act(async () => window.dispatchEvent(new Event("focus")));
    expect(api.miniMessages.mock.calls.at(-1)?.[1]).toEqual({ limit: 30, after: 0 });
    expect(screen.getAllByText(sent.text)).toHaveLength(1);
    expect(screen.getByText(earlier.text)).toBeTruthy();
  });

  it("keeps the original operation after a lost response and retries manually", async () => {
    const { api } = setupTicket();
    api.miniSend.mockRejectedValueOnce(new ApiError("NETWORK_ERROR")).mockResolvedValueOnce(sent);
    const input = await screen.findByRole("textbox", { name: "Сообщение" });
    fireEvent.change(input, { target: { value: sent.text } });
    await waitFor(() => expect((screen.getByRole("button", { name: "Отправить" }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: "Отправить" }));
    const retry = await screen.findByRole("button", { name: "Повторить отправку" });
    expect((input as HTMLTextAreaElement).value).toBe(sent.text);
    expect(api.miniSend).toHaveBeenCalledOnce();
    fireEvent.click(retry);
    await screen.findByText(sent.text);
    expect(api.miniSend.mock.calls[1].slice(0, 2)).toEqual(api.miniSend.mock.calls[0].slice(0, 2));
    expect(api.miniSend.mock.calls[1][2].idempotencyKey).toBe(api.miniSend.mock.calls[0][2].idempotencyKey);
  });

  it("gives corrected text a new key after a definitive rejection", async () => {
    const { api } = setupTicket();
    api.miniSend.mockRejectedValueOnce(new ApiError("VALIDATION_ERROR", 422)).mockResolvedValueOnce(sent);
    const input = await screen.findByRole("textbox", { name: "Сообщение" });
    fireEvent.change(input, { target: { value: "Ошибка" } });
    await waitFor(() => expect((screen.getByRole("button", { name: "Отправить" }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: "Отправить" }));
    await screen.findByText("Сообщение отклонено. Проверьте и исправьте текст.");
    fireEvent.change(input, { target: { value: sent.text } });
    fireEvent.click(screen.getByRole("button", { name: "Отправить" }));
    await screen.findByText(sent.text);
    expect(api.miniSend.mock.calls[1][2].idempotencyKey).not.toBe(api.miniSend.mock.calls[0][2].idempotencyKey);
  });

  it("checks home and ticket after a stale cycle and requires explicit use of the draft", async () => {
    const { api } = setupTicket();
    const reopened = { ...ticket, cycle: 2 };
    api.miniSend.mockRejectedValueOnce(new ApiError("STALE_CYCLE", 409)).mockResolvedValueOnce(sent);
    const input = await screen.findByRole("textbox", { name: "Сообщение" });
    fireEvent.change(input, { target: { value: sent.text } });
    await waitFor(() => expect((screen.getByRole("button", { name: "Отправить" }) as HTMLButtonElement).disabled).toBe(false));
    api.miniTicket.mockResolvedValue(reopened);
    api.miniMessages.mockResolvedValue({ ticket: reopened, items: [], hasOlder: false, hasNewer: false });
    fireEvent.click(screen.getByRole("button", { name: "Отправить" }));
    const keep = await screen.findByRole("button", { name: "Использовать черновик" });
    await waitFor(() => expect((keep as HTMLButtonElement).disabled).toBe(false));
    expect(api.miniHome).toHaveBeenCalledTimes(2);
    expect(api.miniTicket).toHaveBeenCalledTimes(2);
    expect(api.miniSend).toHaveBeenCalledOnce();
    fireEvent.click(keep);
    expect(api.miniSend).toHaveBeenCalledOnce();
    fireEvent.click(screen.getByRole("button", { name: "Отправить" }));
    await screen.findByText(sent.text);
    expect(api.miniSend.mock.calls[1][1]).toEqual({ cycle: 2, text: sent.text });
    expect(api.miniSend.mock.calls[1][2].idempotencyKey).not.toBe(api.miniSend.mock.calls[0][2].idempotencyKey);
  });

  it("honors Retry-After and never sends automatically when the delay expires", async () => {
    vi.useFakeTimers();
    const { api } = setupTicket();
    api.miniSend.mockRejectedValueOnce(new ApiError("BUSY", 503, null, null, 8_000)).mockResolvedValueOnce(sent);
    await act(async () => { await Promise.resolve(); });
    fireEvent.change(screen.getByRole("textbox", { name: "Сообщение" }), { target: { value: sent.text } });
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Отправить" })));
    const retry = screen.getByRole("button", { name: "Повторить отправку" }) as HTMLButtonElement;
    expect(retry.disabled).toBe(true);
    await act(async () => vi.advanceTimersByTimeAsync(7_999));
    expect(retry.disabled).toBe(true);
    await act(async () => vi.advanceTimersByTimeAsync(1));
    expect(retry.disabled).toBe(false);
    expect(api.miniSend).toHaveBeenCalledOnce();
    await act(async () => fireEvent.click(retry));
    expect(api.miniSend).toHaveBeenCalledTimes(2);
    expect(api.miniSend.mock.calls[0][2].idempotencyKey).toBe(api.miniSend.mock.calls[1][2].idempotencyKey);
  });

  it("aborts an in-flight send on leaving the ticket", async () => {
    const { api, view } = setupTicket();
    let finish!: (message: ClientMessage) => void;
    api.miniSend.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
    const input = await screen.findByRole("textbox", { name: "Сообщение" });
    fireEvent.change(input, { target: { value: sent.text } });
    await waitFor(() => expect((screen.getByRole("button", { name: "Отправить" }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: "Отправить" }));
    const signal = api.miniSend.mock.calls[0][2].signal;
    view.unmount();
    expect(signal?.aborted).toBe(true);
    await act(async () => finish(sent));
    expect(api.miniSend).toHaveBeenCalledOnce();
  });

  it("does not offer sending in a closed ticket", async () => {
    const { api } = setupTicket({ ...ticket, status: "closed" });
    await screen.findByText("Обращение закрыто");
    expect(screen.queryByRole("textbox", { name: "Сообщение" })).toBeNull();
    expect(api.miniSend).not.toHaveBeenCalled();
  });
});

describe("Ticket creation", () => {
  it("does not create on mount or cancellation", () => {
    const { api, onBack } = setupCreate();
    expect(api.miniCreate).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Отмена" }));
    expect(onBack).toHaveBeenCalledOnce();
    expect(api.miniCreate).not.toHaveBeenCalled();
  });

  it("confirms once, blocks repeated clicks and opens the returned ticket", async () => {
    const { api, onOpenTicket } = setupCreate();
    let finish!: (value: ClientTicket) => void;
    api.miniCreate.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
    const confirm = screen.getByRole("button", { name: "Создать обращение" });
    fireEvent.click(confirm);
    fireEvent.click(confirm);
    expect(api.miniCreate).toHaveBeenCalledOnce();
    expect(api.miniCreate).toHaveBeenCalledWith({ idempotencyKey: expect.any(String), signal: expect.any(AbortSignal) });
    await act(async () => finish(ticket));
    expect(onOpenTicket).toHaveBeenCalledWith(ticket.id);
  });

  it("retries a lost response with the same idempotency key", async () => {
    const { api, onOpenTicket } = setupCreate();
    api.miniCreate.mockRejectedValueOnce(new ApiError("NETWORK_ERROR"));
    fireEvent.click(screen.getByRole("button", { name: "Создать обращение" }));
    fireEvent.click(await screen.findByRole("button", { name: "Повторить" }));
    await waitFor(() => expect(onOpenTicket).toHaveBeenCalledWith(ticket.id));
    expect(api.miniCreate.mock.calls[0][0].idempotencyKey).toBe(api.miniCreate.mock.calls[1][0].idempotencyKey);
  });

  it("returns to current home if the conflicting ticket is already closed", async () => {
    const { api, onBack, onOpenTicket } = setupCreate();
    api.miniCreate.mockRejectedValue(new ApiError("CLIENT_ACTIVE_TICKET_EXISTS", 409));
    fireEvent.click(screen.getByRole("button", { name: "Создать обращение" }));
    await waitFor(() => expect(onBack).toHaveBeenCalledOnce());
    expect(onOpenTicket).not.toHaveBeenCalled();
  });

  it("retries home, not creation, when conflict recovery fails", async () => {
    const { api, onOpenTicket } = setupCreate();
    api.miniCreate.mockRejectedValue(new ApiError("CLIENT_ACTIVE_TICKET_EXISTS", 409));
    api.miniHome.mockRejectedValueOnce(new ApiError("NETWORK_ERROR"));
    api.miniHome.mockResolvedValue({ ...home, active: ticket });
    fireEvent.click(screen.getByRole("button", { name: "Создать обращение" }));
    fireEvent.click(await screen.findByRole("button", { name: "Повторить" }));
    await waitFor(() => expect(onOpenTicket).toHaveBeenCalledWith(ticket.id));
    expect(api.miniCreate).toHaveBeenCalledOnce();
    expect(api.miniHome).toHaveBeenCalledTimes(2);
  });

  it("recovers an existing active ticket from home after conflict", async () => {
    const { api, onOpenTicket } = setupCreate();
    api.miniCreate.mockRejectedValue(new ApiError("CLIENT_ACTIVE_TICKET_EXISTS", 409));
    api.miniHome.mockResolvedValue({ ...home, active: ticket });
    fireEvent.click(screen.getByRole("button", { name: "Создать обращение" }));
    await waitFor(() => expect(onOpenTicket).toHaveBeenCalledWith(ticket.id));
    expect(api.miniCreate).toHaveBeenCalledOnce();
    expect(api.miniHome).toHaveBeenCalledOnce();
  });
});

describe("Closed ticket actions", () => {
  const closed = { ...ticket, status: "closed" as const, canRate: true, canReopen: true };
  const page = (snapshot: ClientTicket) => ({ ticket: snapshot, items: [], hasOlder: false, hasNewer: false });

  it("rates once with the current cycle and refreshes the flags", async () => {
    const { api } = setupTicket(closed);
    const rated = { ...closed, canRate: false };
    api.miniRate.mockImplementation(async () => {
      api.miniTicket.mockResolvedValue(rated);
      api.miniMessages.mockResolvedValue(page(rated));
      return { score: 5, ratedAt: ticket.createdAt };
    });
    const score = await screen.findByRole("button", { name: "5" });
    fireEvent.click(score);
    expect(api.miniRate).not.toHaveBeenCalled();
    const rate = screen.getByRole("button", { name: "Отправить оценку" });
    fireEvent.click(rate);
    fireEvent.click(rate);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Отправить оценку" })).toBeNull());
    expect(api.miniRate).toHaveBeenCalledExactlyOnceWith(ticket.id, 1, 5, expect.objectContaining({ idempotencyKey: expect.any(String) }));
    expect(api.miniHome).toHaveBeenCalledTimes(2);
    expect(screen.getByRole("button", { name: "Переоткрыть обращение" })).toBeTruthy();
  });

  it("refreshes the flags if the rating was already submitted in the bot", async () => {
    const { api } = setupTicket(closed);
    api.miniRate.mockImplementation(async () => {
      const rated = { ...closed, canRate: false };
      api.miniTicket.mockResolvedValue(rated);
      api.miniMessages.mockResolvedValue(page(rated));
      throw new ApiError("ALREADY_RATED", 409);
    });
    fireEvent.click(await screen.findByRole("button", { name: "1" }));
    fireEvent.click(screen.getByRole("button", { name: "Отправить оценку" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Отправить оценку" })).toBeNull());
    expect(api.miniHome).toHaveBeenCalledTimes(2);
  });

  it("retries reopen with the original operation and restores the composer in the new cycle", async () => {
    const { api } = setupTicket(closed);
    const reopened = { ...ticket, cycle: 2 };
    api.miniReopen.mockRejectedValueOnce(new ApiError("NETWORK_ERROR")).mockImplementationOnce(async () => {
      api.miniTicket.mockResolvedValue(reopened);
      api.miniMessages.mockResolvedValue(page(reopened));
      return reopened;
    });
    fireEvent.click(await screen.findByRole("button", { name: "Переоткрыть обращение" }));
    const retry = await screen.findByRole("button", { name: "Повторить действие" });
    expect(api.miniReopen).toHaveBeenCalledOnce();
    fireEvent.click(retry);
    expect(await screen.findByRole("textbox", { name: "Сообщение" })).toBeTruthy();
    expect(api.miniReopen.mock.calls[0].slice(0, 2)).toEqual([ticket.id, 1]);
    expect(api.miniReopen.mock.calls[1][2].idempotencyKey).toBe(api.miniReopen.mock.calls[0][2].idempotencyKey);
    expect(api.miniSend).not.toHaveBeenCalled();
  });

  it("preserves history and an unsent draft when reopening, requiring explicit draft confirmation", async () => {
    const { api } = setupTicket();
    const input = await screen.findByRole("textbox", { name: "Сообщение" });
    fireEvent.change(input, { target: { value: "Старый черновик" } });
    const previousMessage: ClientMessage = { id: "old", ticketId: ticket.id, seq: 1, sender: "operator", text: "Предыдущий диалог", attachments: [], entities: [], createdAt: ticket.createdAt };
    api.miniMessages.mockResolvedValue({ ...page(closed), items: [previousMessage] });
    await act(async () => window.dispatchEvent(new Event("focus")));
    expect(screen.getByText(previousMessage.text)).toBeTruthy();
    const reopened = { ...ticket, cycle: 2 };
    api.miniReopen.mockImplementation(async () => {
      api.miniTicket.mockResolvedValue(reopened);
      api.miniMessages.mockResolvedValue(page(reopened));
      return reopened;
    });
    fireEvent.click(screen.getByRole("button", { name: "Переоткрыть обращение" }));
    const confirm = await screen.findByRole("button", { name: "Использовать черновик" });
    expect(screen.getByText(previousMessage.text)).toBeTruthy();
    expect((input as HTMLTextAreaElement).value).toBe("Старый черновик");
    expect(api.miniSend).not.toHaveBeenCalled();
    fireEvent.click(confirm);
    expect(api.miniSend).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Отправить" })).toBeTruthy();
  });

  it("reconciles a reopen conflict without resending the operation", async () => {
    const { api } = setupTicket(closed);
    api.miniReopen.mockImplementation(async () => {
      const denied = { ...closed, canReopen: false };
      api.miniTicket.mockResolvedValue(denied);
      api.miniMessages.mockResolvedValue(page(denied));
      throw new ApiError("REOPEN_NOT_ALLOWED", 409);
    });
    fireEvent.click(await screen.findByRole("button", { name: "Переоткрыть обращение" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Переоткрыть обращение" })).toBeNull());
    expect(api.miniReopen).toHaveBeenCalledOnce();
    expect(api.miniHome).toHaveBeenCalledTimes(2);
    expect(screen.getByRole("button", { name: "Отправить оценку" })).toBeTruthy();
  });

});
