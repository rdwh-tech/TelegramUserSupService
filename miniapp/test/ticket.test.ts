import { describe, expect, it } from "vitest";
import type { ClientTicket } from "../src/api/types";
import { getTicketStatus } from "../src/features/tickets/status";

const ticket: ClientTicket = {
  id: "00000004-0000-4000-8000-000000000001", ticketNumber: 1042,
  status: "new", level: "l1", assigned: false, cycle: 1,
  canRate: false, canReopen: false, createdAt: "2026-12-19T10:00:00Z",
};

describe("Client ticket status", () => {
  it.each([
    ["new", "l1", false, "Ожидаем оператора, можно дополнить обращение"],
    ["in_progress", "l1", true, "Оператор подключён"],
    ["in_progress", "l2", false, "Ожидаем старшего специалиста"],
    ["in_progress", "l2", true, "Старший специалист подключён"],
    ["waiting_client", "l1", true, "Поддержка ожидает ответа клиента"],
    ["waiting_client", "l2", true, "Поддержка ожидает ответа клиента"],
  ] as const)("shows %s on %s with assigned=%s", (status, level, assigned, label) => {
    expect(getTicketStatus({ ...ticket, status, level, assigned })).toEqual({ label, canSend: true, canRate: false, canReopen: false });
  });

  it("changes the L2 label when only assignment changes", () => {
    const assigned = { ...ticket, status: "in_progress", level: "l2", assigned: true } as const;
    expect(getTicketStatus(assigned).label).toBe("Старший специалист подключён");
    expect(getTicketStatus({ ...assigned, assigned: false }).label).toBe("Ожидаем старшего специалиста");
  });

  it.each([[false, false], [true, false], [false, true], [true, true]])("closes input and follows action flags %s %s", (canRate, canReopen) => {
    expect(getTicketStatus({ ...ticket, status: "closed", canRate, canReopen })).toEqual({
      label: "Обращение закрыто", canSend: false, canRate, canReopen,
    });
  });
});
