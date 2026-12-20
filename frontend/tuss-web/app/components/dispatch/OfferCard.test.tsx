import { afterEach, expect, it, vi } from "vitest";
import { screen, fireEvent, act } from "@testing-library/react";
import { renderWithProviders } from "~/../test/test-utils";
import { dispatchApi, type Offer, type Desk } from "~/api/dispatch";
import { OfferCard } from "./OfferCard";
import { DispatchProvider } from "~/context/DispatchContext";
import { AvailabilityMenu } from "./AvailabilityMenu";

const serverTime = "2026-03-01T10:00:00Z";
const offer: Offer = {
  id: "a",
  ticketId: "t",
  level: "l1",
  ticketNumber: 42,
  queuedAt: serverTime,
  offeredAt: serverTime,
  expiresAt: "2026-03-01T10:00:45Z",
  canSkip: false,
};
const desk: Desk = {
  serverTime,
  offer,
  settings: {
    mode: "auto",
    version: 2,
    offerSeconds: 45,
    skipLimit: 2,
    cooldownSeconds: 60,
    offlineSeconds: 45,
  },
  presence: {
    operatorId: "a",
    level: "l1",
    availability: "available",
    skipsUsed: 2,
    online: true,
    version: 4,
    lastSeenAt: serverTime,
    activeTicketId: null,
  },
};
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

it("uses the server deadline even without SLA and refreshes once at expiry", async () => {
  vi.useFakeTimers();
  vi.spyOn(dispatchApi, "sla").mockRejectedValue(new Error("offline"));
  const refresh = vi.fn(),
    decide = vi.fn();
  renderWithProviders(
    <OfferCard
      offer={offer}
      serverTime={serverTime}
      pending={false}
      sound={false}
      refresh={refresh}
      decide={decide}
    />,
  );
  expect(screen.getByText("45 с")).toBeInTheDocument();
  expect(screen.queryByText("Пропустить")).toBeNull();
  await act(async () => {
    await vi.advanceTimersByTimeAsync(46000);
  });
  expect(refresh).toHaveBeenCalledTimes(1);
  expect(screen.getByText("Принять")).toBeDisabled();
  expect(decide).not.toHaveBeenCalled();
});

it("prevents duplicate decisions while waiting for the API", async () => {
  vi.spyOn(dispatchApi, "heartbeat").mockResolvedValue({ ...desk, offer: { ...offer, canSkip: true } });
  vi.spyOn(dispatchApi, "sla").mockResolvedValue(null);
  const send = vi.spyOn(dispatchApi, "decide").mockImplementation(() => new Promise(() => {}));
  renderWithProviders(
    <DispatchProvider scope="test" operator>
      <AvailabilityMenu />
    </DispatchProvider>,
  );
  const skip = await screen.findByText("Пропустить");
  fireEvent.click(skip);
  fireEvent.click(skip);
  expect(send).toHaveBeenCalledTimes(1);
  expect(send).toHaveBeenCalledWith("a", "skip", expect.any(String));
  expect(screen.getByText("Принять")).toBeDisabled();
});
it("refreshes on focus and stops heartbeats on logout", async () => {
  vi.useFakeTimers();
  const beat = vi.spyOn(dispatchApi, "heartbeat").mockResolvedValue({ ...desk, offer: null });
  const read = vi.spyOn(dispatchApi, "desk").mockResolvedValue({ ...desk, offer: null });
  const view = renderWithProviders(
    <DispatchProvider scope="test" operator>
      <AvailabilityMenu />
    </DispatchProvider>,
  );
  await act(async () => {
    await vi.advanceTimersByTimeAsync(15000);
  });
  expect(beat).toHaveBeenCalledTimes(2);
  await act(async () => {
    window.dispatchEvent(new Event("focus"));
  });
  expect(read).toHaveBeenCalledTimes(1);
  view.unmount();
  await act(async () => {
    await vi.advanceTimersByTimeAsync(30000);
  });
  expect(beat).toHaveBeenCalledTimes(2);
});
