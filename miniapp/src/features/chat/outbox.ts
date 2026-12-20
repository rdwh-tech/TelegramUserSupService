export interface TextOperation {
  readonly idempotencyKey: string;
  readonly ticketId: string;
  readonly cycle: number;
  readonly text: string;
  readonly state: "sending" | "retry" | "rejected";
}

export function isValidMessageText(text: string): boolean {
  throw new Error("Not implemented");
}

export function createTextOperation(ticketId: string, cycle: number, text: string): TextOperation {
  throw new Error("Not implemented");
}
