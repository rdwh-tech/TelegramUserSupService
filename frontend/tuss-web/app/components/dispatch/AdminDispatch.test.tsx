import { afterEach, expect, it, vi } from "vitest";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { renderWithProviders } from "~/../test/test-utils";
import { dispatchApi } from "~/api/dispatch";
import { apiClient } from "~/api/client";
import { ticketsApi } from "~/api/tickets";
import { DispatchProvider } from "~/context/DispatchContext";
import { ModeControl, StaffDispatch } from "./AdminDispatch";
import { DispatchReport } from "./DispatchReport";
import type { Ticket } from "~/types/ticket";

vi.mock("~/context/AuthContext", () => ({
  useAuth: () => ({ user: { id: "a", role: "admin", companyId: "c" } }),
}));
afterEach(() => vi.restoreAllMocks());

it("warns before removing reservations and sends the version shown to the admin", async () => {
  const settings = {
    mode: "auto" as const,
    version: 5,
    offerSeconds: 45,
    offlineSeconds: 45,
    skipLimit: 2,
    cooldownSeconds: 60,
  };
  vi.spyOn(dispatchApi, "settings").mockResolvedValue(settings);
  const mode = vi.spyOn(dispatchApi, "mode").mockResolvedValue({ ...settings, mode: "manual", version: 6 });
  renderWithProviders(
    <DispatchProvider scope="c:a:admin" operator={false}>
      <ModeControl />
    </DispatchProvider>,
  );
  fireEvent.click(await screen.findByText("Перейти на ручное"));
  expect(screen.getByText(/отменены без штрафа/)).toBeVisible();
  expect(mode).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("Подтвердить"));
  await waitFor(() => expect(mode).toHaveBeenCalledWith("manual", 5));
});

it("requires a reason and submits the assignment shown during confirmation", async () => {
  vi.spyOn(dispatchApi, "operators").mockResolvedValue([
    {
      operatorId: "op",
      availability: "break",
      online: false,
      version: 4,
      activeTicketId: "t",
      level: "l2",
      skipsUsed: 1,
      lastSeenAt: null,
    },
  ]);
  vi.spyOn(ticketsApi, "getTicketById").mockResolvedValue({
    assignmentId: "a",
    assignedOperatorId: "op",
    ticketNumber: 42,
  } as Ticket);
  vi.spyOn(ticketsApi, "getNewTicketsQueue").mockResolvedValue([]);
  vi.spyOn(ticketsApi, "getEscalatedTicketsQueue").mockResolvedValue([]);
  const send = vi.spyOn(dispatchApi, "release").mockResolvedValue({ ticketId: "t", queuedAt: "now" });
  renderWithProviders(<StaffDispatch staff={[]} />);
  fireEvent.click(await screen.findByText("Вернуть тикет"));
  await screen.findByText(/№42/);
  const confirm = screen.getByText("Вернуть в очередь");
  expect(confirm).toBeDisabled();
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "  Конец смены  " } });
  fireEvent.click(confirm);
  await waitFor(() => expect(send).toHaveBeenCalledWith("t", "a", "Конец смены", expect.any(String)));
});

it("maps the report wire format, preserving zeros, rounding seconds and displaying nulls", async () => {
  const total = {
    accepted: 0,
    skipped: 1,
    expired: 2,
    cancelled: 0,
    acceptance_rate: 0,
    median_accept_seconds: null,
    median_queue_seconds: 15.6,
  };
  const get = vi.spyOn(apiClient, "get").mockResolvedValue({ data: { total, rows: [] } });
  const filter = { startDate: "2026-03-01T00:00:00Z", endDate: "2026-03-02T00:00:00Z", operatorId: "op" };
  renderWithProviders(<DispatchReport filter={filter} operators={[]} />);
  expect(await screen.findByText("0%")).toBeVisible();
  expect(screen.getByText("—")).toBeVisible();
  expect(screen.getByText("16 с")).toBeVisible();
  expect(get).toHaveBeenCalledWith(
    "/dispatch",
    expect.objectContaining({
      baseURL: "/analytics/v1",
      params: expect.objectContaining({ operator_id: "op" }),
    }),
  );
});
