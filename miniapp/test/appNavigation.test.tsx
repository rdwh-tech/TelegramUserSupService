import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/app/App";
import type { TelegramWebApp } from "../src/telegram/types";
import type { ClientTicket, HomeResponse } from "../src/api/types";

const companyId = "a0b1c2d3-0123-4567-89ab-cdef01234567";
const ticketId = "00000004-0000-4000-8000-000000000001";
const { miniHome, miniFAQ, miniNews, miniCreate, miniTicket, miniMessages, miniSend, miniDownload } = vi.hoisted(() => ({ miniHome: vi.fn(), miniFAQ: vi.fn(), miniNews: vi.fn(), miniCreate: vi.fn(), miniTicket: vi.fn(), miniMessages: vi.fn(), miniSend: vi.fn(), miniDownload: vi.fn() }));
vi.mock("../src/app/client", () => {
  const snapshot = { status: "ready" };
  return {
    examplesEnabled: false,
    miniappApi: { miniHome, miniFAQ, miniNews, miniCreate, miniTicket, miniMessages, miniSend, miniDownload },
    session: { getSnapshot: () => snapshot, subscribe: () => () => {}, start: vi.fn(), getAccessToken: () => "test-token", clear: vi.fn() },
  };
});

const ticket: ClientTicket = { id: ticketId, ticketNumber: 1042, status: "in_progress", level: "l1", cycle: 1, assigned: true, canRate: false, canReopen: false, createdAt: "2026-12-19T10:00:00Z" };
const home: HomeResponse = { companyName: "Компания", welcome: { text: "Привет", entities: [] }, active: null, lastClosed: null, pendingRatingId: null };

beforeEach(() => {
  vi.clearAllMocks();
  window.history.replaceState(null, "", `/mini/${companyId}`);
  miniHome.mockResolvedValue(home);
  miniTicket.mockResolvedValue(ticket);
  miniMessages.mockImplementation(async (id) => ({ ticket: await miniTicket(id), items: [], hasOlder: false, hasNewer: false }));
  miniCreate.mockResolvedValue({ ...ticket, status: "new", assigned: false });
  miniFAQ.mockResolvedValue([{ id: "1", question: "Вопрос", answer: { text: "Ответ", entities: [] } }]);
  miniNews.mockResolvedValue({ items: [], nextCursor: null });
});
afterEach(() => { cleanup(); delete window.Telegram; });

function telegram() {
  const webApp = {
    initData: "test-init-data", colorScheme: "light", viewportHeight: 640, viewportStableHeight: 640,
    ready: vi.fn(), onEvent: vi.fn(), offEvent: vi.fn(),
    BackButton: { show: vi.fn(), hide: vi.fn(), onClick: vi.fn<(handler: () => void) => void>(), offClick: vi.fn() },
  } satisfies TelegramWebApp;
  window.Telegram = { WebApp: webApp };
  return webApp;
}

describe("Mini App screen navigation", () => {
  it("navigates to help, returns via Telegram BackButton and opens announcements", async () => {
    const webApp = telegram();
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Справка" }));
    expect(await screen.findByText("Ответ")).toBeTruthy();
    await waitFor(() => expect(webApp.BackButton.show).toHaveBeenCalled());
    const back = webApp.BackButton.onClick.mock.calls.at(-1)![0];
    // Telegram invokes the button's registered callback.
    act(() => back());
    fireEvent.click(await screen.findByRole("button", { name: "Объявления" }));
    expect(await screen.findByText("Объявлений пока нет")).toBeTruthy();
  });

  it("opens a ticket by the id from the API and does not create tickets", async () => {
    telegram();
    miniHome.mockResolvedValue({ ...home, active: { id: ticketId, ticketNumber: 1042, status: "in_progress", level: "l1", cycle: 1, assigned: true, canRate: false, canReopen: false, createdAt: "2026-12-19T10:00:00Z" } });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Продолжить диалог" }));
    expect(new URLSearchParams(location.search).get("ticket")).toBe(ticketId);
    expect(await screen.findByText("Оператор подключён")).toBeTruthy();
    expect(miniTicket).toHaveBeenCalledWith(ticketId, expect.objectContaining({ signal: expect.any(AbortSignal) }));
    expect(miniCreate).not.toHaveBeenCalled();
    expect(miniSend).not.toHaveBeenCalled();
  });

  it("opens the creation confirmation without sending a mutation", async () => {
    telegram();
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Создать обращение" }));
    expect(screen.getByText("Новое обращение")).toBeTruthy();
    expect(miniCreate).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Создать обращение" }));
    await waitFor(() => expect(miniCreate).toHaveBeenCalledOnce());
    expect(await screen.findByText("Оператор подключён")).toBeTruthy();
    expect(new URLSearchParams(location.search).get("ticket")).toBe(ticketId);
  });

  it("opens a direct closed-ticket link only after loading home, without creating anything", async () => {
    telegram();
    window.history.replaceState(null, "", `/mini/${companyId}?ticket=${ticketId}`);
    miniTicket.mockResolvedValue({ ...ticket, status: "closed" });
    render(<App />);
    expect(await screen.findByText("Обращение закрыто")).toBeTruthy();
    expect(miniHome.mock.invocationCallOrder[0]).toBeLessThan(miniTicket.mock.invocationCallOrder[0]);
    expect(miniCreate).not.toHaveBeenCalled();
  });
});
