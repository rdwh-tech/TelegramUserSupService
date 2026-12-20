import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../src/api/errors";
import type { MiniappApi } from "../src/api/miniapp";
import type { ClientTicket, HomeResponse } from "../src/api/types";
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
  const api = { miniHome: vi.fn<MiniappApi["miniHome"]>(async () => home), miniTicket: vi.fn<MiniappApi["miniTicket"]>(async () => result) };
  const onBack = vi.fn();
  const view = render(<TicketScreen api={api} ticketId={ticket.id} onBack={onBack} />);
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
    api.miniTicket.mockResolvedValue({ ...assigned, assigned: false });
    act(() => window.dispatchEvent(new Event("focus")));
    expect(await screen.findByText("Ожидаем старшего специалиста")).toBeTruthy();
  });

  it("returns home without displaying previously loaded data after access is denied", async () => {
    const { api, onBack } = setupTicket();
    await screen.findByText("Ожидаем оператора, можно дополнить обращение");
    api.miniTicket.mockRejectedValue(new ApiError("NOT_FOUND", 404));
    act(() => window.dispatchEvent(new Event("focus")));
    await waitFor(() => expect(onBack).toHaveBeenCalledOnce());
    expect(screen.queryByText("Ожидаем оператора, можно дополнить обращение")).toBeNull();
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
