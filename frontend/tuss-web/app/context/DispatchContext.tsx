import { createContext, useContext, useEffect, useState, useRef, useCallback, type ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router";
import { Alert, Snackbar } from "@mui/material";
import { dispatchApi, dispatchError, type Availability, type Desk, type Settings } from "~/api/dispatch";
import { ticketsApi } from "~/api/tickets";
import { useWebSocket } from "./WebSocketContext";
import { OfferCard } from "~/components/dispatch/OfferCard";

interface State {
  settings?: Settings;
  desk?: Desk;
  pending: boolean;
  sound: boolean;
  soundEnabled: (enabled: boolean) => void;
  change: (availability: Availability) => void;
  refresh: () => void;
}
const Context = createContext<State | undefined>(undefined);
export const useDispatchDesk = () => useContext(Context);
export function DispatchProvider({
  children,
  operator,
  scope,
}: {
  children: ReactNode;
  operator: boolean;
  scope: string;
}) {
  const { service, status } = useWebSocket();
  const cache = useQueryClient();
  const navigate = useNavigate();
  const [settings, setSettings] = useState<Settings>();
  const [desk, setDesk] = useState<Desk>();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [sound, setSound] = useState(
    () => typeof window !== "undefined" && localStorage.getItem("dispatch.sound." + scope) === "1",
  );
  const modeVersion = useRef(0);
  modeVersion.current = settings?.version ?? 0;
  const running = useRef(false);
  const alive = useRef(true);
  const keys = useRef(new Map<string, string>());
  const update = useCallback((d: Desk) => {
    setDesk((old) =>
      old &&
      (old.presence.version > d.presence.version || Date.parse(old.serverTime) > Date.parse(d.serverTime))
        ? old
        : d,
    );
    setSettings((old) => (old && old.version > d.settings.version ? old : d.settings));
  }, []);
  const refresh = useCallback(
    async (heartbeat = false) => {
      try {
        if (operator) update(await (heartbeat ? dispatchApi.heartbeat() : dispatchApi.desk()));
        else {
          const next = await dispatchApi.settings();
          setSettings((old) => (old && old.version > next.version ? old : next));
        }
      } catch {
        setError("Нет связи с распределением. Статус может быть устаревшим.");
      }
    },
    [operator, update],
  );
  useEffect(() => {
    alive.current = true;
    void refresh(operator);
    const focus = () => void refresh();
    window.addEventListener("focus", focus);
    const timer = operator ? window.setInterval(() => void refresh(true), 15000) : undefined;
    const off = [
      service.on("dispatch.operator_changed", () => {
        if (operator) void refresh();
        else {
          void cache.invalidateQueries({ queryKey: ["dispatch", "operators", scope] });
          void cache.invalidateQueries({ queryKey: ["company", "staff"] });
        }
      }),
      service.on("dispatch.mode_changed", ({ payload }) => {
        if (payload.version > modeVersion.current) void refresh();
      }),
      service.on("ticket.status_changed", () => {
        if (operator) void refresh();
      }),
    ];
    return () => {
      alive.current = false;
      clearInterval(timer);
      window.removeEventListener("focus", focus);
      off.forEach((stop) => stop());
    };
  }, [service, status, operator, scope, refresh, cache]);
  async function perform(task: () => Promise<void>) {
    if (running.current) return;
    running.current = true;
    setPending(true);
    setError("");
    try {
      await task();
    } catch (e) {
      setError(dispatchError(e));
    } finally {
      if (alive.current) await refresh();
      running.current = false;
      setPending(false);
    }
  }
  function decide(action: "accept" | "skip") {
    const offer = desk?.offer;
    if (!offer) return;
    void perform(async () => {
      const name = offer.id + action;
      const key = keys.current.get(name) ?? crypto.randomUUID();
      keys.current.set(name, key);
      const result = await dispatchApi.decide(offer.id, action, key);
      keys.current.clear();
      await ticketsApi.getMyActiveTicket().catch(() => null);
      if (alive.current && result.outcome === "accepted") navigate("/tickets/" + result.ticketId);
    });
  }
  const change = (availability: Availability) => {
    if (desk)
      void perform(async () => update(await dispatchApi.availability(availability, desk.presence.version)));
  };
  function soundEnabled(enabled: boolean) {
    setSound(enabled);
    localStorage.setItem("dispatch.sound." + scope, enabled ? "1" : "0");
  }
  return (
    <Context.Provider value={{ settings, desk, pending, sound, soundEnabled, change, refresh }}>
      {children}
      {desk?.offer && (
        <OfferCard
          key={desk.offer.id}
          offer={desk.offer}
          serverTime={desk.serverTime}
          sound={sound}
          pending={pending}
          decide={decide}
          refresh={refresh}
        />
      )}
      <Snackbar open={!!error} autoHideDuration={6000} onClose={() => setError("")}>
        <Alert severity="warning">{error}</Alert>
      </Snackbar>
    </Context.Provider>
  );
}
