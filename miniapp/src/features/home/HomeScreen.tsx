import type { MiniappApi } from "../../api/miniapp";

export interface HomeScreenProps {
  api: Pick<MiniappApi, "miniHome">;
  onOpenTicket(ticketId: string): void;
  onOpenHelp(): void;
  onOpenNews(): void;
  onCreate(): void;
}

export function HomeScreen(_props: HomeScreenProps): never {
  throw new Error("Not implemented");
}
