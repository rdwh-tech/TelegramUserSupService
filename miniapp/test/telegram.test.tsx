import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { TelegramEvent, TelegramWebApp } from "../src/telegram/types";
import { useTelegramWebApp } from "../src/telegram/useTelegramWebApp";

function mockWebApp(initData = "auth_date=123&hash=example") {
  const handlers = new Map<TelegramEvent, () => void>();
  const webApp = {
    initData,
    colorScheme: "light",
    viewportHeight: 640,
    viewportStableHeight: 640,
    ready: vi.fn(),
    onEvent: vi.fn((event, handler) => handlers.set(event, handler)),
    offEvent: vi.fn((event, handler) => {
      if (handlers.get(event) === handler) handlers.delete(event);
    }),
    BackButton: {
      show: vi.fn(),
      hide: vi.fn(),
      onClick: vi.fn(),
      offClick: vi.fn(),
    },
  } satisfies TelegramWebApp;
  window.Telegram = { WebApp: webApp };
  return { webApp: webApp as TelegramWebApp & typeof webApp, handlers };
}

afterEach(() => {
  cleanup();
  delete window.Telegram;
});

describe("useTelegramWebApp", () => {
  it("works without the Telegram SDK", () => {
    const { result } = renderHook(() => useTelegramWebApp());
    expect(result.current.webApp).toBeNull();
    expect(result.current.mode).toBe("light");
  });

  it("detects a browser even when the SDK installed an empty WebApp", () => {
    const { webApp } = mockWebApp("");
    const { result } = renderHook(() => useTelegramWebApp());
    expect(result.current.webApp).toBeNull();
    expect(result.current.height).toBeNull();
    expect(webApp.ready).not.toHaveBeenCalled();
  });

  it("initializes Telegram and updates theme, height and safe area", () => {
    const { webApp, handlers } = mockWebApp();
    const { result, unmount } = renderHook(() => useTelegramWebApp());
    expect(webApp.ready).toHaveBeenCalledOnce();
    expect(result.current.webApp).toBe(webApp);
    expect(result.current.mode).toBe("light");
    expect(result.current.height).toBe(640);

    act(() => {
      window.Telegram!.WebApp!.colorScheme = "dark";
      webApp.viewportHeight = 390;
      webApp.viewportStableHeight = 400;
      window.Telegram!.WebApp!.safeAreaInset = { top: 20, right: 0, bottom: 10, left: 0 };
      window.Telegram!.WebApp!.contentSafeAreaInset = { top: 12, right: 0, bottom: 0, left: 0 };
      handlers.get("themeChanged")?.();
      handlers.get("viewportChanged")?.();
      handlers.get("safeAreaChanged")?.();
      handlers.get("contentSafeAreaChanged")?.();
    });
    expect(result.current.mode).toBe("dark");
    expect(result.current.height).toBe(400);
    expect(result.current.safeArea).toEqual({ top: 32, right: 0, bottom: 10, left: 0 });
    unmount();
    expect(handlers.size).toBe(0);
  });

  it("shows BackButton only for an active handler and removes it on exit", () => {
    const { webApp } = mockWebApp();
    const { result, unmount } = renderHook(() => useTelegramWebApp());
    const goHome = vi.fn();
    act(() => result.current.setBackHandler(goHome));
    expect(webApp.BackButton.show).toHaveBeenCalled();
    expect(webApp.BackButton.onClick).toHaveBeenCalledWith(goHome);
    act(() => result.current.setBackHandler(null));
    expect(webApp.BackButton.offClick).toHaveBeenCalledWith(goHome);
    expect(webApp.BackButton.hide).toHaveBeenCalled();

    act(() => result.current.setBackHandler(goHome));
    unmount();
    expect(webApp.BackButton.offClick).toHaveBeenCalledTimes(2);
    expect(webApp.BackButton.hide).toHaveBeenCalled();
  });
});
