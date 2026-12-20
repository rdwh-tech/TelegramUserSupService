import type { ClientTicket } from "../../api/types";

export interface TicketStatus {
  label: string;
  canSend: boolean;
  canRate: boolean;
  canReopen: boolean;
}

export function getTicketStatus(ticket: ClientTicket): TicketStatus {
  throw new Error("Not implemented: getTicketStatus");
}
