import type { Entity, Format } from "~/components/shared/RichText";
import { apiClient } from "./client";

export interface Campaign {
  format?: Format;
  entities?: Entity[];
  id: string;
  messageText: string;
  status: "in_progress" | "completed" | "failed";
  totalRecipients: number;
  sentCount: number;
  failedCount: number;
}

export const broadcastsApi = {
  async create(messageText: string, key: string, format?: Format) {
    const { data } = await apiClient.post<Campaign>(
      "/broadcasts",
      { messageText, format },
      {
        headers: { "Idempotency-Key": key },
      },
    );
    return data;
  },
  async get(id: string) {
    const { data } = await apiClient.get<Campaign>(`/broadcasts/${encodeURIComponent(id)}`);
    return data;
  },
};
