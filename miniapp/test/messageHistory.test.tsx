import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { ClientMessage } from "../src/api/types";
import { MessageHistory } from "../src/features/chat/MessageHistory";
import { type ChatHistory } from "../src/features/chat/history";

const message = (seq: number): ClientMessage => ({ id: `m${seq}`, ticketId: "ticket", seq, sender: "operator", text: `Message ${seq}`, entities: [], attachments: [], createdAt: "2026-12-19T10:00:00Z" });
const initial: ChatHistory = { items: [message(10), message(11)], before: 10, after: 11, hasOlder: true, hasNewer: false, loaded: true };
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it("keeps the first visible message in place when earlier messages are prepended", () => {
  const onLoadOlder = vi.fn();
  const view = render(<MessageHistory history={initial} loading={false} onLoadOlder={onLoadOlder} />);
  const list = screen.getByRole("log", { name: "История сообщений" });
  const first = screen.getByText("Message 10").closest<HTMLElement>("[data-message-id]")!;
  const bounds = (top: number) => ({ top, bottom: top + 50 } as DOMRect);
  vi.spyOn(list, "getBoundingClientRect").mockReturnValue(bounds(0));
  const firstBounds = vi.spyOn(first, "getBoundingClientRect").mockReturnValue(bounds(15));
  list.scrollTop = 100;
  fireEvent.click(screen.getByRole("button", { name: "Загрузить предыдущие сообщения" }));
  expect(onLoadOlder).toHaveBeenCalledOnce();
  firstBounds.mockReturnValue(bounds(115));
  view.rerender(<MessageHistory history={{ ...initial, before: 3, items: [message(3), ...initial.items], hasOlder: false }} loading={false} onLoadOlder={onLoadOlder} />);
  expect(list.scrollTop).toBe(200);
  expect(screen.getByText("Message 3")).toBeTruthy();
});
