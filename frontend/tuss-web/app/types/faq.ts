import type { Entity, Format } from "~/components/shared/RichText";
// app/types/faq.ts
export interface FAQItem {
  format?: Format;
  entities?: Entity[];
  source?: string;
  id: string;
  companyId: string;
  question: string;
  answer: string;
  sortOrder: number;
  isActive: boolean;
  createdAt: string;
  updatedAt: string;
}

export interface CreateFAQPayload {
  format?: Format;
  question: string;
  answer: string;
  sortOrder?: number;
}

export interface UpdateFAQPayload {
  format?: Format;
  question?: string;
  answer?: string;
  sortOrder?: number;
  isActive?: boolean;
}
