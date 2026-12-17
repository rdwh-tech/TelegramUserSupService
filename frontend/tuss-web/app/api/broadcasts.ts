import { apiClient } from "./client";

export interface Campaign {
  id: string;
  messageText: string;
  status: "in_progress" | "completed" | "failed";
  totalRecipients: number;
  sentCount: number;
  failedCount: number;
}

export const broadcastsApi = {
  async create(messageText: string, key: string) {
    const { data } = await apiClient.post<Campaign>("/broadcasts", { messageText }, {
      headers: { "Idempotency-Key": key },
    });
    return data;
  },
  async get(id: string) {
    const { data } = await apiClient.get<Campaign>(`/broadcasts/${encodeURIComponent(id)}`);
    return data;
  },
};
