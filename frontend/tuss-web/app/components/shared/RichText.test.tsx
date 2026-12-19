import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { RichText } from "./RichText";

it("renders server UTF-16 ranges, never interprets client markup", () => {
  render(<RichText text="👋 Привет **текст**" entities={[{ type: "bold", offset: 3, length: 6 }]} />);
  expect(screen.getByText("Привет").tagName).toBe("STRONG");
  expect(screen.getByText(/текст/)).toHaveTextContent("**текст**");
});
it("keeps invalid links inert", () => {
  render(
    <RichText
      text="bad"
      entities={[{ type: "text_link", url: "javascript:alert(1)", offset: 0, length: 3 }]}
    />,
  );
  expect(screen.queryByRole("link")).toBeNull();
  expect(screen.getByText("bad")).toBeVisible();
});
