import { apiClient } from "./client";
import type { SLATimerInfo } from "~/types/sla";

interface Timer {
  actual_minutes: number | null;
  remaining_working_minutes: number | null;
  is_breached: boolean;
}

interface TicketSla {
  is_paused: boolean;
  sla_status: string;
  frt: Timer;
  ttr: Timer;
}

export async function getTicketSla(ticketId: string) {
  const { data } = await apiClient.get<TicketSla>(`/tickets/${ticketId}/sla`, {
    baseURL: "/analytics/v1",
  });
  const timer = (value: Timer): SLATimerInfo => {
    const remaining = value.remaining_working_minutes;
    const minutes = value.actual_minutes ?? remaining;
    const isPaused = data.is_paused && remaining != null && !value.is_breached;
    return {
      status: value.is_breached ? "breached" : isPaused ? "paused"
        : data.sla_status === "warning" && remaining != null ? "warning" : "ok",
      remainingSeconds: Math.round((remaining ?? 0) * 60),
      formattedTime: minutes == null ? "—" : `${Math.round(minutes)} мин.${value.actual_minutes != null ? " (факт)" : ""}`,
      isPaused,
    };
  };
  return { frt: timer(data.frt), ttr: timer(data.ttr) };
}
