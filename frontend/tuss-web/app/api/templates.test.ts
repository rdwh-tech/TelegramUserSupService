import { afterEach, expect, it, vi } from "vitest";
import { apiClient } from "./client";
import { templatesApi } from "./templates";

const input = { title: "Ответ", category: "Общие", source: "{{greeting}}" };
const item = { ...input, id: "t", updatedAt: "now", version: 2, archived: false };
const path = "/company/reply-templates";
afterEach(() => vi.restoreAllMocks());

it("uses the archive filter and sends the idempotency key only in the creation header", async () => {
  const get = vi.spyOn(apiClient, "get").mockResolvedValue({ data: [item] });
  const post = vi.spyOn(apiClient, "post").mockResolvedValue({ data: item });
  expect(await templatesApi.list()).toEqual([item]);
  expect(get).toHaveBeenCalledWith(path, { params: { archived: false } });
  await templatesApi.list(true);
  expect(get).toHaveBeenLastCalledWith(path, { params: { archived: true } });
  expect(await templatesApi.create(input, "key")).toEqual(item);
  expect(post).toHaveBeenCalledWith(path, input, { headers: { "Idempotency-Key": "key" } });
});

it("sends editable fields on replace and only the selected version for rendering", async () => {
  const put = vi.spyOn(apiClient, "put").mockResolvedValue({ data: item });
  const draft = { source: "Здравствуйте!", missing: [], version: 2 };
  const post = vi.spyOn(apiClient, "post").mockResolvedValue({ data: draft });
  await templatesApi.replace(item);
  expect(put).toHaveBeenCalledWith(path + "/t", { ...input, version: 2, archived: false });
  expect(await templatesApi.render("ticket", item)).toEqual(draft);
  expect(post).toHaveBeenCalledWith("/tickets/ticket/reply-templates/t/render", { version: 2 });
});
