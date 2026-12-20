import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../src/api/errors";
import type { MiniappApi } from "../src/api/miniapp";
import type { ClientTicket, HomeResponse } from "../src/api/types";
import { HomeScreen } from "../src/features/home/HomeScreen";

const activeTicket: ClientTicket = {
  id: "00000004-0000-4000-8000-000000000001", ticketNumber: 1042,
  status: "in_progress", level: "l1", cycle: 1, assigned: true,
  canRate: false, canReopen: false, createdAt: "2026-12-19T10:00:00Z",
};
const lastClosed: ClientTicket = { ...activeTicket, id: "00000004-0000-4000-8000-000000000002", ticketNumber: 1041, status: "closed", canRate: true };
const home: HomeResponse = { companyName: "Компания", welcome: { text: "Добро пожаловать", entities: [] }, active: null, lastClosed: null, pendingRatingId: null };

function setup(miniHome = vi.fn<MiniappApi["miniHome"]>(async () => home)) {
  const props = { api: { miniHome }, onOpenTicket: vi.fn(), onOpenHelp: vi.fn(), onOpenNews: vi.fn(), onCreate: vi.fn() };
  render(<HomeScreen {...props} />);
  return props;
}

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("Home screen", () => {
  it("offers creation only after a successful response without an active ticket", async () => {
    const props = setup();
    expect(screen.queryByRole("button", { name: "Создать обращение" })).toBeNull();
    expect(await screen.findByText("Компания")).toBeTruthy();
    expect(screen.getByText("Добро пожаловать")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Создать обращение" }));
    expect(props.onCreate).toHaveBeenCalledOnce();
  });

  it("opens the active ticket, last closed ticket and pending rating by their own ids", async () => {
    const ratingId = "00000004-0000-4000-8000-000000000003";
    const props = setup(vi.fn(async () => ({ ...home, active: activeTicket, lastClosed, pendingRatingId: ratingId })));
    fireEvent.click(await screen.findByRole("button", { name: "Продолжить диалог" }));
    expect(props.onOpenTicket).toHaveBeenLastCalledWith(activeTicket.id);
    expect(screen.queryByRole("button", { name: "Создать обращение" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Открыть обращение" }));
    expect(props.onOpenTicket).toHaveBeenLastCalledWith(lastClosed.id);
    fireEvent.click(screen.getByRole("button", { name: "Оценить обращение" }));
    expect(props.onOpenTicket).toHaveBeenLastCalledWith(ratingId);
    fireEvent.click(screen.getByRole("button", { name: "Справка" }));
    fireEvent.click(screen.getByRole("button", { name: "Объявления" }));
    expect(props.onOpenHelp).toHaveBeenCalledOnce();
    expect(props.onOpenNews).toHaveBeenCalledOnce();
  });

  it("refreshes at 15 seconds and after focus, and stops on unmount", async () => {
    vi.useFakeTimers();
    const miniHome = vi.fn(async () => home);
    const props = { api: { miniHome }, onOpenTicket: vi.fn(), onOpenHelp: vi.fn(), onOpenNews: vi.fn(), onCreate: vi.fn() };
    const view = render(<HomeScreen {...props} />);
    await act(async () => { await Promise.resolve(); });
    expect(miniHome).toHaveBeenCalledTimes(1);
    await act(async () => { await vi.advanceTimersByTimeAsync(15_000); });
    expect(miniHome).toHaveBeenCalledTimes(2);
    await act(async () => { window.dispatchEvent(new Event("focus")); });
    expect(miniHome).toHaveBeenCalledTimes(3);
    view.unmount();
    await vi.advanceTimersByTimeAsync(30_000);
    expect(miniHome).toHaveBeenCalledTimes(3);
  });

  it("does not offer creation from an outdated response after a refresh fails", async () => {
    const miniHome = vi.fn(async () => home);
    setup(miniHome);
    await screen.findByText("Компания");
    miniHome.mockRejectedValueOnce(new ApiError("NETWORK_ERROR"));
    await act(async () => { window.dispatchEvent(new Event("focus")); });
    await waitFor(() => expect((screen.getByRole("button", { name: "Создать обращение" }) as HTMLButtonElement).disabled).toBe(true));
    expect(screen.getByText("Компания")).toBeTruthy();
  });

  it("shows a 404 for home without scheduling a repeating request", async () => {
    vi.useFakeTimers();
    const miniHome = vi.fn(async () => { throw new ApiError("NOT_FOUND", 404); });
    setup(miniHome);
    await act(async () => { await Promise.resolve(); });
    expect(screen.getByRole("alert")).toBeTruthy();
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
    expect(miniHome).toHaveBeenCalledOnce();
  });
});

describe("Home refresh lifecycle", () => {
  it("pauses while hidden, refreshes immediately on return, and ignores a late aborted response", async () => {
    vi.useFakeTimers();
    const visibility = vi.spyOn(document, "hidden", "get").mockReturnValue(false);
    let resolve!: (value: HomeResponse) => void;
    const miniHome = vi.fn<MiniappApi["miniHome"]>(async () => home);
    miniHome.mockImplementationOnce(() => new Promise((done) => { resolve = done; }));
    const props = setup(miniHome);
    const signal = props.api.miniHome.mock.calls[0][0]?.signal;
    visibility.mockReturnValue(true);
    await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
    expect(signal?.aborted).toBe(true);
    await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
    expect(miniHome).toHaveBeenCalledOnce();
    visibility.mockReturnValue(false);
    await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
    expect(miniHome).toHaveBeenCalledTimes(2);
    expect(screen.getByText("Компания")).toBeTruthy();
    await act(async () => { resolve({ ...home, companyName: "Устаревший ответ" }); });
    expect(screen.queryByText("Устаревший ответ")).toBeNull();
  });

  it("honors Retry-After even when focus returns early", async () => {
    vi.useFakeTimers();
    const miniHome = vi.fn(async () => home).mockRejectedValueOnce(new ApiError("SERVICE_UNAVAILABLE", 503, null, null, 8000));
    setup(miniHome);
    await act(async () => { await Promise.resolve(); });
    await act(async () => { window.dispatchEvent(new Event("focus")); await vi.advanceTimersByTimeAsync(7999); });
    expect(miniHome).toHaveBeenCalledOnce();
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    expect(miniHome).toHaveBeenCalledTimes(2);
    expect(screen.getByText("Компания")).toBeTruthy();
  });
});
