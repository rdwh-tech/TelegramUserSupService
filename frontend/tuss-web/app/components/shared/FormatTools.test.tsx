import { act, fireEvent, render, renderHook } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { apiClient } from "~/api/client";
import { FormatTools, escapeText, unresolved, usePreview } from "./FormatTools";

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

it("debounces preview and discards a late response even if the transport ignores abort", async () => {
  vi.useFakeTimers();
  let finish!: () => void;
  const post = vi
    .spyOn(apiClient, "post")
    .mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = () => resolve({ data: { text: "old" } });
        }),
    )
    .mockResolvedValueOnce({ data: { text: "new" } });
  const { result, rerender } = renderHook((source: string) => usePreview(source, "message", true), {
    initialProps: "ignore",
  });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(299);
  });
  expect(post).not.toHaveBeenCalled();
  rerender("old");
  await act(async () => {
    await vi.advanceTimersByTimeAsync(300);
  });
  const signal = post.mock.calls[0][2]?.signal;
  expect(signal?.aborted).toBe(false);
  rerender("new");
  expect(signal?.aborted).toBe(true);
  await act(async () => {
    await vi.advanceTimersByTimeAsync(300);
  });
  expect(post).toHaveBeenCalledTimes(2);
  expect(result.current?.data?.text).toBe("new");
  await act(async () => finish());
  expect(result.current?.data?.text).toBe("new");
});

it("does not preview blank or disabled input and recovers after failure", async () => {
  vi.useFakeTimers();
  const post = vi
    .spyOn(apiClient, "post")
    .mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValueOnce({ data: { text: "ok" } });
  const { result, rerender } = renderHook(({ source, on }) => usePreview(source, "faq", on), {
    initialProps: { source: " ", on: true },
  });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(310);
  });
  rerender({ source: "test", on: false });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(310);
  });
  expect(post).not.toHaveBeenCalled();
  rerender({ source: "test", on: true });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(310);
  });
  expect(result.current?.error).toMatch(/Предпросмотр недоступен/);
  rerender({ source: "ok", on: true });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(310);
  });
  expect(result.current?.data?.text).toBe("ok");
});
it("distinguishes escaped braces from unresolved variables", () => {
  expect(unresolved(escapeText("{{first_name}} **test**"))).toBe(false);
  expect(unresolved("\\\\{{first_name}}")).toBe(true);
});

it("escapes unchanged plain FAQ answers when enabling Markdown", () => {
  const change = vi.fn();
  const value = "**literal**";
  const { getByRole } = render(
    <FormatTools
      input={{ current: null }}
      value={value}
      legacyPlain={value}
      change={change}
      format="plain"
      setFormat={vi.fn()}
      target="faq"
    />,
  );
  fireEvent.click(getByRole("button", { name: "Markdown" }));
  expect(change).toHaveBeenCalledWith(escapeText(value));
});
