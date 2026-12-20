import { describe, expect, it } from "vitest";
import type { ClientMessage, MessagesPage } from "../src/api/types";
import { applyHistoryPage, emptyHistory, mergeHistory } from "../src/features/chat/history";

const ticket = { id: "ticket", ticketNumber: 1, status: "new", level: "l1", cycle: 1, assigned: false, canRate: false, canReopen: false, createdAt: "2026-12-19T10:00:00Z" } as const;
const message = (seq: number): ClientMessage => ({ id: `m${seq}`, ticketId: ticket.id, seq, sender: "operator", text: `Message ${seq}`, entities: [], attachments: [], createdAt: ticket.createdAt });
const page = (seqs: number[], hasOlder = false, hasNewer = false): MessagesPage => ({ ticket, items: seqs.map(message), hasOlder, hasNewer });

describe("Chat history", () => {
  it("keeps the GET cursor behind a locally merged POST and deduplicates subsequent GET", () => {
    const initial = applyHistoryPage(emptyHistory, page([13]), {});
    const sent = mergeHistory(initial, [message(15)]);
    expect(sent.after).toBe(13);
    const caughtUp = applyHistoryPage(sent, page([14, 15]), { after: 13 });
    expect(caughtUp.items.map(item => item.seq)).toEqual([13, 14, 15]);
    expect(caughtUp.after).toBe(15);
  });

  it("preserves independent boundaries, flags and gaps", () => {
    const initial = applyHistoryPage(emptyHistory, page([13, 10], true, true), {});
    const older = applyHistoryPage(initial, page([3, 5], false, true), { before: 10 });
    expect(older).toMatchObject({ before: 3, after: 13, hasOlder: false, hasNewer: true });
    const newer = applyHistoryPage(older, page([17], true, false), { after: 13 });
    expect(newer).toMatchObject({ before: 3, after: 17, hasOlder: false, hasNewer: false });
    expect(newer.items.map(item => item.seq)).toEqual([3, 5, 10, 13, 17]);
  });

  it("keeps request cursors on empty pages and starts an empty chat at after=0", () => {
    const initial = applyHistoryPage(emptyHistory, page([]), {});
    expect(initial).toMatchObject({ before: null, after: 0, loaded: true });
    const filled = applyHistoryPage(initial, page([7, 9], false, false), { after: 0 });
    expect(filled).toMatchObject({ before: 7, after: 9 });
    expect(applyHistoryPage(filled, page([]), { after: 9 }).after).toBe(9);
    expect(applyHistoryPage(filled, page([]), { before: 7 }).before).toBe(7);
  });
});

it("merges local messages without mutating the previous history or advancing either boundary", () => {
  const initial = applyHistoryPage(emptyHistory, page([3, 5], true), {});
  const local = mergeHistory(initial, [message(7), { ...message(5), text: "Updated" }]);
  expect(local).toMatchObject({ before: 3, after: 5, hasOlder: true });
  expect(local.items.map(item => item.seq)).toEqual([3, 5, 7]);
  expect(local.items[1].text).toBe("Updated");
  expect(initial.items[1].text).toBe("Message 5");
});
