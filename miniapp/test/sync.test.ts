import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../src/api/errors";
import type { MiniappApi } from "../src/api/miniapp";
import type { ClientMessage, ClientTicket, MessagesPage } from "../src/api/types";
import { useChatSync } from "../src/features/chat/sync";

const ticket: ClientTicket = { id: "ticket", ticketNumber: 1, status: "in_progress", level: "l2", cycle: 1, assigned: true, canRate: false, canReopen: false, createdAt: "2026-12-19T10:00:00Z" };
const message = (seq: number, ticketId = ticket.id): ClientMessage => ({ id: `${ticketId}-${seq}`, ticketId, seq, sender: "operator", text: String(seq), entities: [], attachments: [], createdAt: ticket.createdAt });
const page = (seqs: number[], options: Partial<MessagesPage> = {}): MessagesPage => ({ ticket, items: seqs.map(seq => message(seq)), hasOlder: false, hasNewer: false, ...options });
function setup() {
  const api = {
    miniHome: vi.fn<MiniappApi["miniHome"]>(async () => ({ companyName: "Support", welcome: { text: "", entities: [] }, active: ticket, lastClosed: null, pendingRatingId: null })),
    miniTicket: vi.fn<MiniappApi["miniTicket"]>(async id => ({ ...ticket, id })),
    miniMessages: vi.fn<MiniappApi["miniMessages"]>(async () => page([])),
  };
  const onBack = vi.fn();
  const checkSession = vi.fn(() => true);
  const options = { api, ticketId: ticket.id, onBack, checkSession };
  return { api, onBack, checkSession, options };
}
const flush = async () => { await act(async () => { await Promise.resolve(); }); };
afterEach(() => { cleanup(); vi.useRealTimers(); vi.restoreAllMocks(); });

describe("Chat synchronization", () => {
  it("uses sequential GET pages immediately and updates the ticket even when no messages arrive", async () => {
    vi.useFakeTimers();
    const { api, options } = setup();
    api.miniMessages.mockResolvedValueOnce(page([10], { hasNewer: true })).mockResolvedValueOnce(page([12], { hasNewer: true })).mockResolvedValueOnce(page([], { ticket: { ...ticket, assigned: false } }));
    const { result } = renderHook(() => useChatSync(options));
    await flush();
    expect(api.miniMessages.mock.calls.map(call => call[1])).toEqual([{ limit: 30 }, { limit: 30, after: 10 }, { limit: 30, after: 12 }]);
    expect(result.current.ticket?.assigned).toBe(false);
    expect(result.current.history.items.map(item => item.seq)).toEqual([10, 12]);
    await act(async () => vi.advanceTimersByTimeAsync(4_000));
    expect(api.miniMessages.mock.calls[3][1]).toEqual({ limit: 30, after: 12 });
  });

  it("loads older history without rolling back the status", async () => {
    const { api, options } = setup();
    api.miniMessages.mockResolvedValueOnce(page([10], { hasOlder: true, ticket: { ...ticket, assigned: false } })).mockResolvedValueOnce(page([3], { hasNewer: true }));
    const { result } = renderHook(() => useChatSync(options));
    await flush();
    act(() => result.current.loadOlder());
    await flush();
    expect(api.miniMessages.mock.calls[1][1]).toEqual({ limit: 30, before: 10 });
    expect(result.current.ticket?.assigned).toBe(false);
    expect(result.current.history.items.map(item => item.seq)).toEqual([3, 10]);
  });

  it("respects retry delay, pauses in background and checks session on return", async () => {
    vi.useFakeTimers();
    const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(false);
    const { api, options, checkSession } = setup();
    api.miniMessages.mockResolvedValueOnce(page([10])).mockRejectedValueOnce(new ApiError("BUSY", 503, null, null, 8_000));
    const { result } = renderHook(() => useChatSync(options));
    await flush();
    await act(async () => vi.advanceTimersByTimeAsync(4_000));
    expect(result.current.failed).toBe(true);
    expect(result.current.history.items.map(item => item.seq)).toEqual([10]);
    await act(async () => vi.advanceTimersByTimeAsync(4_000));
    expect(api.miniMessages).toHaveBeenCalledTimes(2);
    hidden.mockReturnValue(true);
    act(() => document.dispatchEvent(new Event("visibilitychange")));
    await act(async () => vi.advanceTimersByTimeAsync(10_000));
    expect(api.miniMessages).toHaveBeenCalledTimes(2);
    checkSession.mockReturnValue(false);
    hidden.mockReturnValue(false);
    act(() => document.dispatchEvent(new Event("visibilitychange")));
    await flush();
    expect(api.miniMessages).toHaveBeenCalledTimes(2);
    expect(checkSession).toHaveBeenCalled();
  });

  it("aborts a previous ticket and ignores its late response", async () => {
    const { api, options } = setup();
    let finish!: (value: MessagesPage) => void;
    api.miniMessages.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; })).mockResolvedValueOnce(page([], { ticket: { ...ticket, id: "next" }, items: [message(1, "next")] }));
    const { result, rerender } = renderHook(({ ticketId }) => useChatSync({ ...options, ticketId }), { initialProps: { ticketId: ticket.id } });
    await flush();
    const signal = api.miniMessages.mock.calls[0][2]?.signal;
    rerender({ ticketId: "next" });
    await flush();
    expect(signal?.aborted).toBe(true);
    await act(async () => finish(page([99])));
    expect(result.current.history.items.map(item => item.ticketId)).toEqual(["next"]);
  });

  it("clears the history and exits when the ticket becomes inaccessible", async () => {
    const { api, options, onBack } = setup();
    api.miniMessages.mockResolvedValueOnce(page([10])).mockRejectedValueOnce(new ApiError("NOT_FOUND", 404));
    const { result } = renderHook(() => useChatSync(options));
    await flush();
    act(() => window.dispatchEvent(new Event("focus")));
    await flush();
    expect(result.current.history.items).toEqual([]);
    expect(result.current.ticket).toBeNull();
    expect(onBack).toHaveBeenCalledOnce();
  });
});
