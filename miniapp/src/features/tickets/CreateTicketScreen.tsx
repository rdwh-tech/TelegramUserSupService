import type { MiniappApi } from "../../api/miniapp";

export interface CreateTicketScreenProps {
  api: Pick<MiniappApi, "miniCreate" | "miniHome">;
  onOpenTicket(ticketId: string): void;
  onBack(): void;
}

export function CreateTicketScreen(props: CreateTicketScreenProps) {
  return null; // Not implemented yet.
}
