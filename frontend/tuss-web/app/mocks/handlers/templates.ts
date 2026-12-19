import { http, HttpResponse } from "msw";
import type { Template, TemplateInput } from "~/api/templates";

const path = "*/api/company/reply-templates";
const rows: Template[] = [
  {
    id: crypto.randomUUID(),
    title: "Снимок экрана",
    category: "Диагностика",
    source: "**{{greeting}}** Пришлите снимок экрана.",
    version: 1,
    archived: false,
    updatedAt: new Date().toISOString(),
  },
];
const requests = new Map<string, Template>();
const conflict = (code = "VERSION_CONFLICT") => HttpResponse.json({ error: { code } }, { status: 409 });
export const templateHandlers = [
  http.get(path, ({ request }) => {
    const q = new URL(request.url).searchParams;
    return HttpResponse.json(rows.filter((t) => t.archived === (q.get("archived") === "true")));
  }),
  http.post(path, async ({ request }) => {
    const input = (await request.json()) as TemplateInput;
    const key = request.headers.get("Idempotency-Key");
    if (!key) return new HttpResponse(null, { status: 422 });
    if (requests.has(key)) return HttpResponse.json(requests.get(key), { status: 201 });
    if (rows.some((t) => !t.archived && t.title === input.title)) return conflict("TEMPLATE_TITLE_TAKEN");
    const row = {
      ...input,
      id: crypto.randomUUID(),
      version: 1,
      archived: false,
      updatedAt: new Date().toISOString(),
    };
    rows.push(row);
    requests.set(key, row);
    return HttpResponse.json(row, { status: 201 });
  }),
  http.put(path + "/:id", async ({ request, params }) => {
    const i = rows.findIndex((t) => t.id === params.id);
    const input = (await request.json()) as Template;
    if (rows[i]?.version !== input.version) return conflict();
    if (!input.archived && rows.some((t) => t.id !== params.id && !t.archived && t.title === input.title))
      return conflict("TEMPLATE_TITLE_TAKEN");
    rows[i] = { ...rows[i], ...input, version: input.version + 1, updatedAt: new Date().toISOString() };
    return HttpResponse.json(rows[i]);
  }),
  http.post("*/api/tickets/:ticket/reply-templates/:id/render", async ({ request, params }) => {
    const t = rows.find((t) => t.id === params.id);
    if (!t || t.archived) return conflict("TEMPLATE_ARCHIVED");
    if (t.version !== ((await request.json()) as { version: number }).version) return conflict();
    const source = t.source
      .replaceAll("{{first_name}}", "Ира")
      .replaceAll("{{greeting}}", "Здравствуйте, Ира!")
      .replaceAll("{{ticket_number}}", "1042")
      .replaceAll("{{company_name}}", "Пример");
    return HttpResponse.json({ source, missing: [], version: t.version });
  }),
  // Lightweight mock for the sample template. The complete md1 parser lives in the API.
  http.post("*/api/format/preview", async ({ request }) => {
    const { source } = (await request.json()) as { source: string };
    const entities: { type: string; offset: number; length: number }[] = [];
    let removed = 0;
    const text = source.replace(/\*\*([^*]+)\*\*/g, (_, value: string, index: number) => {
      entities.push({ type: "bold", offset: index - removed, length: value.length });
      removed += 4;
      return value;
    });
    return HttpResponse.json({ text, entities });
  }),
];
