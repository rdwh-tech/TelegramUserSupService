// app/types/websocket.ts
import type { Ticket, TicketStatus } from "./ticket";
import type { TicketMessage } from "./message";

export type WebSocketConnectionStatus =
  | "connected"
  | "connecting"
  | "reconnecting"
  | "disconnected";

export interface TicketCreatedEvent {
  type: "ticket.created";
  payload: {
    ticket: Ticket;
  };
}

export interface TicketAssignedEvent {
  type: "ticket.assigned";
  payload: {
    ticketId: string;
    assignedTo: string;
    operatorName?: string;
  };
}

export interface TicketStatusChangedEvent {
  type: "ticket.status_changed";
  payload: {
    ticketId: string;
    status: TicketStatus;
    previousStatus?: TicketStatus;
    resolution?: string;
    escalatedReason?: string;
  };
}

export interface ChatMessageReceivedEvent {
  type: "chat.message_received";
  payload: {
    ticketId: string;
    message: TicketMessage;
  };
}

export interface StaffUpdatedEvent {
  type: "operator.invited" | "staff.updated";
  payload: {
    companyId: string;
    operatorId?: string;
  };
}

export type WebSocketEvent =
  | {type:"dispatch.operator_changed";payload:{operatorId:string;version:number}}
  | {type:"dispatch.queue_changed";payload:{ticketId:string;level:"l1"|"l2"}}
  | {type:"dispatch.mode_changed";payload:{version:number}}
  | TicketCreatedEvent
  | TicketAssignedEvent
  | TicketStatusChangedEvent
  | ChatMessageReceivedEvent
  | { type: "chat.delivery_updated"; payload: {
      ticketId: string; messageId: string; deliveryStatus: "delivered" | "failed";
    } }
  | { type: "sla.metrics_updated"; payload: { ticketId: string } }
  | { type: "sla.breached"; payload: { ticketId: string } }
  | StaffUpdatedEvent;

export type WebSocketEventType = WebSocketEvent["type"];
