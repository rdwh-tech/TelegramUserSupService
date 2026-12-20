import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Announcement } from "../src/api/types";
import { FaqScreen } from "../src/features/help/FaqScreen";
import { NewsScreen } from "../src/features/help/NewsScreen";

const announcement = (id: string, text: string): Announcement => ({ id, body: { text, entities: [] }, publishedAt: "2026-12-19T10:00:00Z" });
afterEach(cleanup);

describe("Help and announcements", () => {
  it("shows FAQ questions and answers in server order", async () => {
    const miniFAQ = vi.fn(async () => [
      { id: "1", question: "Вопрос Б", answer: { text: "Ответ Б", entities: [] } },
      { id: "2", question: "Вопрос А", answer: { text: "Ответ А", entities: [] } },
    ]);
    render(<FaqScreen api={{ miniFAQ }} onBack={vi.fn()} />);
    expect(await screen.findByText("Вопрос Б")).toBeTruthy();
    expect(screen.getByText("Ответ А")).toBeTruthy();
    expect(screen.getByText("Вопрос Б").compareDocumentPosition(screen.getByText("Вопрос А")) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("renders an empty FAQ", async () => {
    render(<FaqScreen api={{ miniFAQ: async () => [] }} onBack={vi.fn()} />);
    expect(await screen.findByText("Частых вопросов пока нет")).toBeTruthy();
  });

  it("keeps loaded announcements and retries the same opaque cursor without sorting", async () => {
    const cursor = "opaque+/=cursor";
    const miniNews = vi.fn()
      .mockResolvedValueOnce({ items: [announcement("2", "Второе")], nextCursor: cursor })
      .mockRejectedValueOnce(new Error("network error"))
      .mockResolvedValueOnce({ items: [announcement("1", "Первое")], nextCursor: null });
    render(<NewsScreen api={{ miniNews }} onBack={vi.fn()} />);
    expect(await screen.findByText("Второе")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Загрузить ещё" }));
    await screen.findByRole("alert");
    expect(screen.getByText("Второе")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Повторить" }));
    expect(await screen.findByText("Первое")).toBeTruthy();
    expect(miniNews).toHaveBeenNthCalledWith(2, { cursor, limit: 30 }, { signal: expect.any(AbortSignal) });
    expect(miniNews).toHaveBeenNthCalledWith(3, { cursor, limit: 30 }, { signal: expect.any(AbortSignal) });
    expect(screen.getByText("Второе").compareDocumentPosition(screen.getByText("Первое")) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    await waitFor(() => expect(screen.queryByRole("button", { name: "Загрузить ещё" })).toBeNull());
  });
});
