import type { Insets, TelegramMode, TelegramWebApp } from "./types";

export interface TelegramState {
  webApp: TelegramWebApp | null;
  mode: TelegramMode;
  height: number | null;
  safeArea: Insets;
  setBackHandler(handler: (() => void) | null): void;
}

export function useTelegramWebApp(): TelegramState {
  throw new Error("useTelegramWebApp is not implemented");
}
