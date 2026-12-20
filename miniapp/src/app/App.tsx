import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { Box, CssBaseline, ThemeProvider } from "@mui/material";
import { parseLaunchRoute } from "./launchRoute";
import { buildM3Theme } from "../theme/m3Theme";
import { useTelegramWebApp } from "../telegram/useTelegramWebApp";
import { EmptyState, ErrorState, LoadingState } from "../ui/ScreenState";
import { M3Button } from "../ui/M3Button";
import { examplesEnabled, miniappApi, session } from "./client";
import { HomeScreen } from "../features/home/HomeScreen";
import { FaqScreen } from "../features/help/FaqScreen";
import { NewsScreen } from "../features/help/NewsScreen";

type Screen = "home" | "help" | "news" | "create";

export function App() {
  const { webApp, mode, height, safeArea, setBackHandler } = useTelegramWebApp();
  const [route, setRoute] = useState(() => parseLaunchRoute(window.location.pathname, window.location.search));
  const [screen, setScreen] = useState<Screen>("home");
  const mainRef = useRef<HTMLElement>(null);
  const theme = useMemo(() => buildM3Theme({ preset: "telegram", mode, density: "comfortable" }), [mode]);

  const openHome = useCallback(() => {
    const url = new URL(window.location.href);
    url.searchParams.delete("ticket");
    window.history.replaceState(window.history.state, "", url);
    setRoute(parseLaunchRoute(url.pathname, url.search));
    setScreen("home");
  }, []);

  const openTicket = useCallback((ticketId: string) => {
    const url = new URL(window.location.href);
    url.searchParams.set("ticket", ticketId);
    window.history.pushState(window.history.state, "", url);
    setRoute(parseLaunchRoute(url.pathname, url.search));
    setScreen("home");
  }, []);

  useEffect(() => {
    const handleNavigation = () => {
      const next = parseLaunchRoute(window.location.pathname, window.location.search);
      if (next?.companyId.toLowerCase() !== route?.companyId.toLowerCase() && session.getSnapshot().status !== "idle") {
        session.clear("COMPANY_CHANGED");
      }
      setRoute(next);
      setScreen("home");
    };
    window.addEventListener("popstate", handleNavigation);
    return () => window.removeEventListener("popstate", handleNavigation);
  }, [route?.companyId]);

  useEffect(() => {
    setBackHandler(webApp && (route?.ticketId || screen !== "home") ? openHome : null);
  }, [webApp, route?.ticketId, screen, openHome, setBackHandler]);

  useEffect(() => {
    if (mainRef.current) mainRef.current.scrollTop = 0;
  }, [screen, route?.ticketId]);

  const sessionState = useSyncExternalStore(session.subscribe, session.getSnapshot);
  const companyId = route?.companyId;
  const initData = examplesEnabled ? "local-example" : webApp?.initData;

  useEffect(() => {
    if (companyId && initData) void session.start(companyId, initData);
    else if (session.getSnapshot().status !== "idle") session.clear("COMPANY_CHANGED");
  }, [companyId, initData]);

  useEffect(() => {
    const check = () => { session.getAccessToken(); };
    document.addEventListener("visibilitychange", check);
    window.addEventListener("focus", check);
    return () => {
      document.removeEventListener("visibilitychange", check);
      window.removeEventListener("focus", check);
    };
  }, []);

  const padding = (side: keyof typeof safeArea) => `max(env(safe-area-inset-${side}, 0px), ${safeArea[side]}px)`;

  return (
    <ThemeProvider theme={theme}>
      <CssBaseline />
      <Box
        className="app-shell"
        sx={{
          ...(height !== null && { height: `${height}px` }),
          paddingTop: padding("top"),
          paddingRight: padding("right"),
          paddingBottom: padding("bottom"),
          paddingLeft: padding("left"),
          bgcolor: "background.default",
        }}
      >
        <Box ref={mainRef} component="main" className="app-screen" sx={{ p: 2 }}>
          {!webApp && !examplesEnabled ? (
            <EmptyState title="Откройте приложение в Telegram" description="Перейдите в чат с ботом поддержки и откройте приложение из его меню." />
          ) : !route ? (
            <ErrorState title="Некорректная ссылка" description="Откройте приложение из меню своего бота поддержки." />
          ) : sessionState.status === "ended" ? (
            <ErrorState
              title={sessionState.reason === "BOT_UNAVAILABLE" ? "Поддержка недоступна" : "Не удалось продолжить сеанс"}
              description={sessionState.reason === "BOT_START_REQUIRED"
                ? "Отправьте /start в личном чате с ботом и откройте приложение снова."
                : "Закройте приложение и откройте его заново из меню бота."}
            />
          ) : sessionState.status !== "ready" ? (
            <LoadingState title="Подключаемся к поддержке…" />
          ) : route.ticketId ? (
            <>
              <EmptyState title="Обращение" description="Данные обращения пока недоступны." icon="chat" />
              <M3Button fullWidth variant="outlined" onClick={openHome}>На главную</M3Button>
            </>
          ) : screen === "help" ? (
            <FaqScreen api={miniappApi} onBack={openHome} />
          ) : screen === "news" ? (
            <NewsScreen api={miniappApi} onBack={openHome} />
          ) : screen === "create" ? (
            <>
              <EmptyState title="Новое обращение" description="Создание обращений будет доступно после подключения этого раздела." icon="chat" />
              <M3Button fullWidth variant="outlined" onClick={openHome}>На главную</M3Button>
            </>
          ) : (
            <HomeScreen api={miniappApi} onOpenTicket={openTicket} onOpenHelp={() => setScreen("help")} onOpenNews={() => setScreen("news")} onCreate={() => setScreen("create")} />
          )}
        </Box>
      </Box>
    </ThemeProvider>
  );
}
