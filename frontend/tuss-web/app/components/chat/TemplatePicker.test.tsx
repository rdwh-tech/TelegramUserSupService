import { afterEach, it, expect, vi } from "vitest";
import { screen, fireEvent, waitFor, act } from "@testing-library/react";
import { renderWithProviders } from "~/../test/test-utils";
import { templatesApi } from "~/api/templates";
import { MessageComposer } from "./MessageComposer";

const item = {
  title: "Ответ",
  source: "{{greeting}}",
  category: "Общие",
  version: 2,
  id: "t",
  updatedAt: "",
  archived: false,
};
afterEach(() => vi.restoreAllMocks());
async function pick() {
  vi.spyOn(templatesApi, "list").mockResolvedValue([item]);
  fireEvent.click(screen.getByText("Шаблоны"));
  fireEvent.click(await screen.findByText("Вставить"));
}
it("replaces a selection, escapes existing plain text and waits for explicit send", async () => {
  const render = vi
    .spyOn(templatesApi, "render")
    .mockResolvedValue({ version: 2, source: "**Привет**", missing: [] });
  const send = vi.fn().mockResolvedValue(undefined);
  renderWithProviders(<MessageComposer ticketId="1" onSendMessage={send} />);
  const field = screen.getByTestId("message-input-textarea") as HTMLTextAreaElement;
  fireEvent.change(field, { target: { value: "*a* xyz!" } });
  field.setSelectionRange(4, 7);
  await pick();
  await waitFor(() => expect(field).toHaveValue("\\*a\\* **Привет**!"));
  expect(render).toHaveBeenCalledWith("1", item);
  expect(send).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId("send-message-button"));
  expect(send).toHaveBeenCalledWith("\\*a\\* **Привет**!", [], "md1");
});
it("selects missing names and blocks sending until resolved", async () => {
  vi.spyOn(templatesApi, "render").mockResolvedValue({
    version: 2,
    source: "Имя {{first_name}}!",
    missing: ["first_name"],
  });
  renderWithProviders(<MessageComposer ticketId="1" onSendMessage={vi.fn()} />);
  const field = screen.getByTestId("message-input-textarea") as HTMLTextAreaElement;
  await pick();
  await waitFor(() =>
    expect(field.value.slice(field.selectionStart, field.selectionEnd)).toBe("{{first_name}}"),
  );
  const send = screen.getByTestId("send-message-button");
  expect(send).toBeDisabled();
  fireEvent.change(field, { target: { value: "Имя Ира!" } });
  expect(send).toBeEnabled();
});
it("ignores a late response from the previous ticket", async () => {
  type Draft = Awaited<ReturnType<typeof templatesApi.render>>;
  let resolve!: (value: Draft) => void;
  const pending = new Promise<Draft>((done) => {
    resolve = done;
  });
  const render = vi.spyOn(templatesApi, "render").mockReturnValue(pending);
  const view = renderWithProviders(<MessageComposer key="1" ticketId="1" onSendMessage={vi.fn()} />);
  await pick();
  await waitFor(() => expect(render).toHaveBeenCalled());
  view.rerender(<MessageComposer key="2" ticketId="2" onSendMessage={vi.fn()} />);
  await act(async () => {
    resolve({ version: 2, source: "old", missing: [] });
    await pending;
  });
  expect(screen.getByTestId("message-input-textarea")).toHaveValue("");
});
