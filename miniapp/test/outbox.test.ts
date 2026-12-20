import { describe, expect, it } from "vitest";
import { createTextOperation, isValidMessageText } from "../src/features/chat/outbox";

describe("Text outbox", () => {
  it("accepts text from one to four thousand characters", () => {
    expect(isValidMessageText("")).toBe(false);
    expect(isValidMessageText("а")).toBe(true);
    expect(isValidMessageText("👋".repeat(4000))).toBe(true);
    expect(isValidMessageText("а".repeat(4001))).toBe(false);
  });

  it("preserves the exact payload and key when repeating an operation", () => {
    const operation = createTextOperation("ticket", 2, "  Привет\n");
    const retry = { ...operation, state: "retry" };
    expect(retry).toEqual({
      ticketId: "ticket", cycle: 2, text: "  Привет\n", state: "retry",
      idempotencyKey: expect.stringMatching(/^[\da-f-]{36}$/i),
    });
    expect(retry.idempotencyKey).toBe(operation.idempotencyKey);
    expect(operation.state).toBe("sending");
  });

  it("assigns a new key to corrected text and rejects invalid text", () => {
    const original = createTextOperation("ticket", 1, "Ошибка");
    const corrected = createTextOperation("ticket", 1, "Исправление");
    expect(corrected.idempotencyKey).not.toBe(original.idempotencyKey);
    expect(() => createTextOperation("ticket", 1, "")).toThrow();
  });
});
