import { afterEach, expect, it, vi } from "vitest";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { renderWithProviders } from "~/../test/test-utils";
import * as auth from "~/context/AuthContext";
import { templatesApi } from "~/api/templates";
import TemplatesRoute from "./admin.templates";

function render(role: "admin" | "operator_l1") {
  vi.spyOn(auth, "useAuth").mockReturnValue({
    user: {
      id: "1",
      role,
      login: "test",
      companyId: "company",
      fullName: "Test",
      isBlocked: false,
      createdAt: "",
      updatedAt: "",
    },
    isAuthenticated: true,
    isLoading: false,
    login: vi.fn(),
    register: vi.fn(),
    logout: vi.fn(),
    refreshUser: vi.fn(),
  });
  renderWithProviders(<TemplatesRoute />);
}

afterEach(() => vi.restoreAllMocks());
const item = {
  title: "Ответ",
  source: "Текст",
  category: "Общие",
  version: 2,
  id: "t",
  updatedAt: "",
  archived: false,
};
it("does not fetch the admin catalog as an operator", () => {
  const list = vi.spyOn(templatesApi, "list");
  render("operator_l1");
  expect(screen.queryByText("Создать шаблон")).toBeNull();
  expect(list).not.toHaveBeenCalled();
});
it("preserves local edits and requires explicit acceptance of a newer version", async () => {
  vi.spyOn(templatesApi, "list")
    .mockResolvedValueOnce([item])
    .mockResolvedValue([{ ...item, source: "Чужая правка", version: 3 }]);
  const save = vi
    .spyOn(templatesApi, "replace")
    .mockRejectedValueOnce({
      isAxiosError: true,
      response: { data: { error: { code: "VERSION_CONFLICT" } } },
    })
    .mockResolvedValue(item);
  render("admin");
  fireEvent.click(await screen.findByText("Изменить"));
  const field = screen.getByDisplayValue("Текст");
  fireEvent.change(field, { target: { value: "Моя правка" } });
  fireEvent.click(screen.getByText("Сохранить"));
  fireEvent.click(await screen.findByText(/Оставить мой текст/));
  expect(field).toHaveValue("Моя правка");
  fireEvent.click(screen.getByText("Сохранить"));
  await waitFor(() => expect(save).toHaveBeenLastCalledWith({ ...item, source: "Моя правка", version: 3 }));
});
it("restores archived templates using their current version", async () => {
  vi.spyOn(templatesApi, "list").mockImplementation(async (archived) =>
    archived ? [{ ...item, archived: true }] : [],
  );
  const save = vi.spyOn(templatesApi, "replace").mockResolvedValue(item);
  render("admin");
  fireEvent.click(screen.getByText("Архив"));
  fireEvent.click(await screen.findByText("Восстановить"));
  await waitFor(() => expect(save).toHaveBeenCalledWith(item));
});

it("reuses the create key after timeout and rotates it when the draft changes", async () => {
  vi.spyOn(templatesApi, "list").mockResolvedValue([]);
  const create = vi
    .spyOn(templatesApi, "create")
    .mockRejectedValueOnce(new Error("timeout"))
    .mockRejectedValueOnce(new Error("timeout"))
    .mockResolvedValue(item);
  render("admin");
  fireEvent.click(screen.getByText("Создать шаблон"));
  const save = screen.getByText("Сохранить");
  expect(save).toBeDisabled();
  const fill = (name: RegExp, value: string) =>
    fireEvent.change(screen.getByRole("textbox", { name }), { target: { value } });
  fill(/^Название/, "Ответ");
  fill(/^Категория/, "Общие");
  fill(/^Текст шаблона/, "Текст");
  for (let i = 0; i < 2; i++) {
    fireEvent.click(save);
    await waitFor(() => expect(create).toHaveBeenCalledTimes(i + 1));
    await screen.findByText(/Не удалось выполнить запрос/);
  }
  const key = create.mock.calls[0][1];
  expect(key).toBeTruthy();
  expect(create.mock.calls[1][1]).toBe(key);
  fill(/^Текст шаблона/, "Новая версия");
  fireEvent.click(save);
  await waitFor(() => expect(create).toHaveBeenCalledTimes(3));
  expect(create.mock.calls[2][1]).not.toBe(key);
  expect(create.mock.calls[2][0].source).toBe("Новая версия");
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
});
