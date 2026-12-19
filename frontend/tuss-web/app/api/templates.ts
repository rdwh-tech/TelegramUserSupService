import { apiClient } from "./client";
import { isAxiosError } from "axios";

export interface TemplateInput {
  title: string;
  category: string;
  source: string;
}
export interface Template extends TemplateInput {
  id: string;
  archived: boolean;
  version: number;
  updatedAt: string;
}
interface Draft {
  source: string;
  missing: string[];
  version: number;
}
const path = "/company/reply-templates";

export const templatesApi = {
  async list(archived = false) {
    return (await apiClient.get<Template[]>(path, { params: { archived } })).data;
  },
  async create(input: TemplateInput, key: string) {
    return (await apiClient.post<Template>(path, input, { headers: { "Idempotency-Key": key } })).data;
  },
  async replace(t: Template) {
    const { title, category, source, version, archived } = t;
    return (await apiClient.put<Template>(path + "/" + t.id, { title, category, source, version, archived }))
      .data;
  },
  async render(ticketId: string, t: Template) {
    return (
      await apiClient.post<Draft>(
        `/tickets/` + encodeURIComponent(ticketId) + "/reply-templates/" + t.id + "/render",
        { version: t.version },
      )
    ).data;
  },
};
export function templateError(error: unknown) {
  const code = isAxiosError(error) ? error.response?.data?.error?.code : null;
  switch (code) {
    case "VERSION_CONFLICT":
      return "Шаблон изменился. Сверьте черновик с последней версией.";
    case "TEMPLATE_TITLE_TAKEN":
      return "Такое название уже занято. Выберите другое.";
    case "TEMPLATE_ARCHIVED":
      return "Шаблон уже в архиве. Выберите другой.";
    case "UNKNOWN_VARIABLE":
      return "Неизвестная переменная. Используйте кнопки над текстом.";
    case "TEXT_TOO_LONG":
      return "Текст после подстановки превышает 4000 символов.";
    case "UNSAFE_LINK":
      return "Используйте ссылки с протоколом HTTP или HTTPS.";
    case "VALIDATION_ERROR":
      return "Проверьте поля и уберите переменные из кода и адресов ссылок.";
    case "ACCESS_DENIED":
    case "NOT_FOUND":
      return "Доступ к тикету или шаблону изменился. Обновите страницу.";
    default:
      return "Не удалось выполнить запрос. Повторите попытку.";
  }
}
