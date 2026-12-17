import { afterEach, expect, it, vi } from "vitest";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { renderWithProviders } from "~/../test/test-utils";
import * as auth from "~/context/AuthContext";
import { broadcastsApi } from "~/api/broadcasts";
import BroadcastRoute from "./admin.broadcasts";

function render(role: "admin" | "operator_l1") {
  vi.spyOn(auth, "useAuth").mockReturnValue({
    user: { id: "1", role, login: "test", companyId: "company", fullName: "Test",
      isBlocked: false, createdAt: "", updatedAt: "" },
    isAuthenticated: true, isLoading: false, login: vi.fn(), register: vi.fn(),
    logout: vi.fn(), refreshUser: vi.fn(),
  });
  renderWithProviders(<BroadcastRoute />);
}

afterEach(() => {
  vi.restoreAllMocks();
  localStorage.removeItem("tuss.broadcast.company");
});

it("hides broadcasts from operators", () => {
  render("operator_l1");
  expect(screen.queryByText("Проверить рассылку")).not.toBeInTheDocument();
});

it("requires confirmation and retries with the same request key", async () => {
  const campaign = { id: "abc", messageText: "Привет", totalRecipients: 2,
    sentCount: 1, failedCount: 1, status: "completed" as const };
  const create = vi.spyOn(broadcastsApi, "create").mockRejectedValueOnce(new Error("timeout"))
    .mockResolvedValue(campaign);
  vi.spyOn(broadcastsApi, "get").mockResolvedValue(campaign);
  render("admin");
  const preview = screen.getByText("Проверить рассылку");
  expect(preview).toBeDisabled();
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "Привет" } });
  fireEvent.click(preview);
  fireEvent.click(screen.getByText("Отмена"));
  expect(create).not.toHaveBeenCalled();
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  fireEvent.click(preview);
  fireEvent.click(screen.getByText("Отправить всем"));
  fireEvent.click(await screen.findByText("Повторить запрос"));
  expect(await screen.findByText("Завершена")).toBeInTheDocument();
  expect(create.mock.calls[0][1]).toHaveLength(36);
  expect(create.mock.calls[1]).toEqual(create.mock.calls[0]);
  expect(localStorage.getItem("tuss.broadcast.company")).toBe("abc");
});
