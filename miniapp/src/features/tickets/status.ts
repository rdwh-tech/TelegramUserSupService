import type { ClientTicket } from "../../api/types";

export interface TicketStatus {
  label: string;
  canSend: boolean;
  canRate: boolean;
  canReopen: boolean;
}

export function getTicketStatus(ticket: ClientTicket): TicketStatus {
  let label: string;
  if (ticket.status === "closed") {
    label = "Обращение закрыто";
  } else if (ticket.status === "waiting_client") {
    label = "Поддержка ожидает ответа клиента";
  } else if (ticket.level === "l2") {
    label = ticket.assigned ? "Старший специалист подключён" : "Ожидаем старшего специалиста";
  } else {
    label = ticket.assigned && ticket.status === "in_progress"
      ? "Оператор подключён"
      : "Ожидаем оператора, можно дополнить обращение";
  }
  const closed = ticket.status === "closed";
  return { label, canSend: !closed, canRate: closed && ticket.canRate, canReopen: closed && ticket.canReopen };
}
