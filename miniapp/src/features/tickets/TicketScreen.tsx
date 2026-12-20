import type { MiniappApi } from "../../api/miniapp";

export interface TicketScreenProps {
  api: Pick<MiniappApi, "miniHome" | "miniTicket">;
  ticketId: string;
  onBack(): void;
}

export function TicketScreen(props: TicketScreenProps) {
  return null; // Not implemented yet.
}
