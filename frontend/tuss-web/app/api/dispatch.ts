import { apiClient } from "./client";
import { isAxiosError } from "axios";

export const labels = { off_shift: "Вне смены", available: "На линии", lunch: "На обеде", break: "Перерыв" };
export type Availability = keyof typeof labels;
export interface Settings {
  mode: "manual" | "auto";
  version: number;
  skipLimit: number;
  offerSeconds: number;
  cooldownSeconds: number;
  offlineSeconds: number;
}
export interface Presence {
  operatorId: string;
  level: "l1" | "l2";
  availability: Availability;
  online: boolean;
  activeTicketId: string | null;
  skipsUsed: number;
  version: number;
  lastSeenAt: string | null;
}
export interface Offer {
  id: string;
  ticketId: string;
  ticketNumber: number;
  level: "l1" | "l2";
  queuedAt: string;
  offeredAt: string;
  expiresAt: string;
  canSkip: boolean;
}
export interface Desk {
  settings: Settings;
  serverTime: string;
  presence: Presence;
  offer: Offer | null;
}
interface Decision {
  offerId: string;
  ticketId: string;
  outcome: "accepted" | "skipped";
  decidedAt: string;
}
const company = "/company/dispatch",
  desk = "/operator/dispatch";
const headers = (key: string) => ({ headers: { "Idempotency-Key": key } });
export const dispatchApi = {
  async settings() {
    return (await apiClient.get<Settings>(company)).data;
  },
  async mode(mode: Settings["mode"], version: number) {
    return (await apiClient.put<Settings>(company, { mode, version })).data;
  },
  async operators() {
    return (await apiClient.get<Presence[]>(company + "/operators")).data;
  },
  async desk() {
    return (await apiClient.get<Desk>(desk)).data;
  },
  async heartbeat() {
    return (await apiClient.post<Desk>(desk + "/heartbeat")).data;
  },
  async availability(availability: Availability, version: number) {
    return (await apiClient.put<Desk>(desk + "/availability", { availability, version })).data;
  },
  async decide(id: string, action: "accept" | "skip", key: string) {
    return (await apiClient.post<Decision>("/operator/offers/" + id + "/" + action, undefined, headers(key)))
      .data;
  },
  async release(id: string, assignmentId: string, reason: string, key: string) {
    return (
      await apiClient.post<{ ticketId: string; queuedAt: string }>(
        "/tickets/" + id + "/release",
        { assignmentId, reason },
        headers(key),
      )
    ).data;
  },
  async sla(id: string) {
    const { data } = await apiClient.post<{
      items: {
        ticket_id: string;
        frt: { remaining_working_minutes: number | null };
        ttr: { remaining_working_minutes: number | null };
      }[];
    }>("/tickets/sla-batch", { ticket_ids: [id] }, { baseURL: "/analytics/v1" });
    return data.items.find((x) => x.ticket_id === id) ?? null;
  },
};
export function dispatchError(error: unknown) {
  const messages: Record<string, string> = {
    VERSION_CONFLICT: "Статус изменился. Проверьте обновлённые данные.",
    OFFER_EXPIRED: "Время на принятие истекло. Вы на перерыве.",
    OPERATOR_UNAVAILABLE: "Предложение снято. Проверьте свой статус.",
    OFFER_RESOLVED: "Предложение уже обработано.",
    SKIP_LIMIT_REACHED: "Лимит пропусков исчерпан.",
    ASSIGNMENT_CHANGED: "Назначение изменилось. Обновите список сотрудников.",
    ACCESS_DENIED: "Доступ изменился. Обновите страницу.",
  };
  const code = isAxiosError(error) ? error.response?.data?.error?.code : "";
  return messages[code] ?? "Не удалось сохранить изменение. Попробуйте ещё раз.";
}
