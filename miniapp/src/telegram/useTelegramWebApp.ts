import { useCallback, useEffect, useRef, useState } from "react";
import type { Insets, TelegramEvent, TelegramMode, TelegramWebApp } from "./types";

export interface TelegramState {
  webApp: TelegramWebApp | null;
  mode: TelegramMode;
  height: number | null;
  safeArea: Insets;
  setBackHandler(handler: (() => void) | null): void;
}

const EMPTY_INSETS: Insets = { top: 0, right: 0, bottom: 0, left: 0 };
const EVENTS: TelegramEvent[] = ["themeChanged", "viewportChanged", "safeAreaChanged", "contentSafeAreaChanged"];

function readViewport(webApp: TelegramWebApp | null) {
  if (!webApp) return { mode: "light" as const, height: null, safeArea: EMPTY_INSETS };

  const height = webApp.viewportStableHeight || webApp.viewportHeight;
  const visualHeight = window.visualViewport?.height;
  const safe = webApp.safeAreaInset ?? EMPTY_INSETS;
  const content = webApp.contentSafeAreaInset ?? EMPTY_INSETS;

  return {
    mode: webApp.colorScheme === "dark" ? "dark" as const : "light" as const,
    height: height > 0 ? Math.min(height, visualHeight || height) : null,
    safeArea: {
      top: safe.top + content.top,
      right: safe.right + content.right,
      bottom: safe.bottom + content.bottom,
      left: safe.left + content.left,
    },
  };
}

export function useTelegramWebApp(): TelegramState {
  const [webApp] = useState(() => {
    const candidate = window.Telegram?.WebApp;
    return candidate?.initData ? candidate : null;
  });
  const [viewport, setViewport] = useState(() => readViewport(webApp));
  const [backHandler, updateBackHandler] = useState<(() => void) | null>(null);
  const readyCalled = useRef(false);

  const setBackHandler = useCallback((handler: (() => void) | null) => {
    updateBackHandler(() => handler);
  }, []);

  useEffect(() => {
    if (!webApp) return;

    const update = () => setViewport(readViewport(webApp));
    const visualViewport = window.visualViewport;
    EVENTS.forEach((event) => webApp.onEvent(event, update));
    visualViewport?.addEventListener("resize", update);
    update();
    if (!readyCalled.current) {
      webApp.ready();
      readyCalled.current = true;
    }

    return () => {
      EVENTS.forEach((event) => webApp.offEvent(event, update));
      visualViewport?.removeEventListener("resize", update);
    };
  }, [webApp]);

  useEffect(() => {
    const button = webApp?.BackButton;
    if (!button) return;
    if (!backHandler) {
      button.hide();
      return;
    }

    button.onClick(backHandler);
    button.show();
    return () => {
      button.offClick(backHandler);
      button.hide();
    };
  }, [webApp, backHandler]);

  return { webApp, ...viewport, setBackHandler };
}
