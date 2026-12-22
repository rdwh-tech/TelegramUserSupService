import { useEffect, useRef, useState } from "react";
import { ApiError, recoveryDelay } from "../../api/errors";
import type { MiniappApi } from "../../api/miniapp";
import { isRichText, type ClientMessage, type ClientTicket, type MessagesPage, type MessagesQuery } from "../../api/types";
import { applyHistoryPage, emptyHistory, mergeHistory, type ChatHistory } from "./history";

export interface ChatSyncOptions {
  api: Pick<MiniappApi, "miniHome" | "miniTicket" | "miniMessages">;
  ticketId: string;
  onBack(): void;
  checkSession(): boolean;
}

export interface ChatSyncResult {
  ticket: ClientTicket | null;
  history: ChatHistory;
  failed: boolean;
  loading: boolean;
  loadOlder(): void;
  retry(): void;
  acceptSent(message: ClientMessage): void;
  refreshTicket(): void;
}

const INTERVAL = 4_000;
const LIMIT = 30;

function validateTicket(ticket: ClientTicket, ticketId: string) {
  if (typeof ticket?.id !== "string" || ticket.id.toLowerCase() !== ticketId.toLowerCase() ||
      !Number.isInteger(ticket.ticketNumber) || ticket.ticketNumber < 1 ||
      !Number.isSafeInteger(ticket.cycle) || ticket.cycle < 1 ||
      !["new", "in_progress", "waiting_client", "closed"].includes(ticket.status) ||
      !["l1", "l2"].includes(ticket.level) || typeof ticket.assigned !== "boolean" || typeof ticket.canRate !== "boolean" || typeof ticket.canReopen !== "boolean") {
    throw new ApiError("UNEXPECTED_RESPONSE");
  }
}

export function validateMessage(message: ClientMessage, ticketId: string) {
  if (!isRichText(message) || typeof message.id !== "string" ||
        typeof message.ticketId !== "string" || message.ticketId.toLowerCase() !== ticketId.toLowerCase() ||
        !Number.isSafeInteger(message.seq) || message.seq < 1 || !["client", "operator"].includes(message.sender) ||
        !Array.isArray(message.attachments) || message.attachments.some(file => typeof file?.id !== "string" || typeof file.fileName !== "string") ||
        typeof message.createdAt !== "string" || !Number.isFinite(Date.parse(message.createdAt))) {
    throw new ApiError("UNEXPECTED_RESPONSE");
  }
}

function validatePage(page: MessagesPage, ticketId: string) {
  validateTicket(page?.ticket, ticketId);
  if (!Array.isArray(page.items) || page.items.length > LIMIT ||
      typeof page.hasOlder !== "boolean" || typeof page.hasNewer !== "boolean") {
    throw new ApiError("UNEXPECTED_RESPONSE");
  }
  for (const message of page.items) validateMessage(message, ticketId);
}

export function useChatSync({ api, ticketId, onBack, checkSession }: ChatSyncOptions): ChatSyncResult {
  const [ticket, setTicket] = useState<ClientTicket | null>(null);
  const [history, setHistory] = useState(emptyHistory);
  const [failed, setFailed] = useState(false);
  const [loading, setLoading] = useState(true);
  const actions = useRef({ loadOlder: () => {}, retry: () => {}, acceptSent: (_message: ClientMessage) => {}, refreshTicket: () => {} });

  useEffect(() => {
    let current = emptyHistory;
    let pending: AbortController | null = null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let disposed = false;
    let stopped = false;
    let homeLoaded = false;
    let ticketLoaded = false;
    let failures = 0;
    let retryAt = 0;
    let retryOlder = false;
    setTicket(null);
    setHistory(emptyHistory);
    setFailed(false);
    setLoading(true);

    function schedule(delay: number) {
      clearTimeout(timer);
      if (!disposed && !stopped && !document.hidden) timer = setTimeout(() => void refresh(retryOlder), delay);
    }

    function clearData() {
      current = emptyHistory;
      setHistory(current);
      setTicket(null);
      setLoading(false);
    }

    async function refresh(older = false) {
      if (disposed || stopped || pending || document.hidden) return;
      if (!checkSession()) { stopped = true; clearData(); return; }
      if (Date.now() < retryAt) { schedule(retryAt - Date.now()); return; }
      if (older && (!current.hasOlder || current.before === null)) return;
      clearTimeout(timer);
      retryOlder = older;
      const request = new AbortController();
      pending = request;
      const inactive = () => disposed || request.signal.aborted;
      const options = { signal: request.signal };
      setLoading(true);
      try {
        if (!homeLoaded) {
          await api.miniHome(options);
          if (inactive()) return;
          homeLoaded = true;
        }
        if (!ticketLoaded) {
          const result = await api.miniTicket(ticketId, options);
          if (inactive()) return;
          validateTicket(result, ticketId);
          ticketLoaded = true;
          setTicket(result);
        }
        let query: MessagesQuery = older ? { limit: LIMIT, before: current.before! }
          : current.loaded ? { limit: LIMIT, after: current.after } : { limit: LIMIT };
        while (!inactive()) {
          const page = await api.miniMessages(ticketId, query, options);
          if (inactive()) return;
          validatePage(page, ticketId);
          current = applyHistoryPage(current, page, query);
          setHistory(current);
          // Older pages cannot replace the last forward ticket snapshot.
          if (query.before === undefined) setTicket(page.ticket);
          if (query.before !== undefined || !current.hasNewer) break;
          if (current.after === query.after || page.items.length === 0) throw new ApiError("UNEXPECTED_RESPONSE");
          query = { limit: LIMIT, after: current.after };
        }
        failures = 0;
        retryAt = 0;
        retryOlder = false;
        setFailed(false);
        schedule(older ? 0 : INTERVAL);
      } catch (error) {
        if (inactive()) return;
        if (error instanceof ApiError && [401, 403, 404].includes(error.status)) {
          clearData();
          stopped = true;
          if (homeLoaded) onBack();
          else setFailed(true);
        } else {
          setFailed(true);
          retryOlder = older;
          if (!(error instanceof ApiError) || [0, 429, 503].includes(error.status) || error.code === "UNEXPECTED_RESPONSE") {
            const delay = recoveryDelay(error, failures++);
            retryAt = Date.now() + delay;
            schedule(delay);
          } else stopped = true;
        }
      } finally {
        if (pending === request) {
          pending = null;
          if (!inactive()) setLoading(false);
        }
      }
    }

    function onVisibilityChange() {
      if (document.hidden) {
        clearTimeout(timer);
        pending?.abort();
        pending = null;
        setLoading(false);
      } else void refresh(retryOlder);
    }
    const onFocus = () => void refresh(retryOlder);
    actions.current = {
      loadOlder: () => { if (!retryOlder) void refresh(true); },
      retry: () => { stopped = false; void refresh(retryOlder); },
      acceptSent: message => {
        if (disposed || stopped) return;
        current = mergeHistory(current, [message]);
        setHistory(current);
      },
      refreshTicket: () => {
        if (disposed || stopped) return;
        pending?.abort();
        pending = null;
        homeLoaded = false;
        ticketLoaded = false;
        retryOlder = false;
        void refresh();
      },
    };
    document.addEventListener("visibilitychange", onVisibilityChange);
    window.addEventListener("focus", onFocus);
    void refresh();
    return () => {
      disposed = true;
      pending?.abort();
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisibilityChange);
      window.removeEventListener("focus", onFocus);
    };
  }, [api, ticketId, onBack, checkSession]);

  const matchesTicket = ticket?.id.toLowerCase() === ticketId.toLowerCase();
  return {
    ticket: matchesTicket ? ticket : null,
    history: matchesTicket ? history : emptyHistory,
    failed, loading,
    loadOlder: () => actions.current.loadOlder(), retry: () => actions.current.retry(),
    acceptSent: message => actions.current.acceptSent(message), refreshTicket: () => actions.current.refreshTicket(),
  };
}
