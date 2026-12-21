import type { MiniappApi } from "../../../api/miniapp";
import type { ClientTicket } from "../../../api/types";

interface ClosedTicketActionsProps {
  api: Pick<MiniappApi, "miniRate" | "miniReopen">;
  ticket: ClientTicket;
  ready: boolean;
  checkSession(): boolean;
  onRefresh(): void;
  onBack(): void;
}

export function ClosedTicketActions(_props: ClosedTicketActionsProps) {
  return <div>Действия закрытого обращения ещё не реализованы</div>;
}
