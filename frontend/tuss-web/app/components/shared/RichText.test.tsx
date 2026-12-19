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

it("ignores overlapping and invalid ranges without losing visible content", () => {
  const { container } = render(
    <RichText
      text="text link"
      entities={[
        { type: "code", offset: -1, length: 2 },
        { type: "italic", offset: 0, length: 4 },
        { type: "bold", offset: 1, length: 3 },
        { type: "pre", offset: 4, length: 0 },
        { type: "strikethrough", offset: 4, length: 20 },
        { type: "text_link", offset: 5, length: 4, url: "https://example.org" },
      ]}
    />,
  );
  expect(container.textContent).toBe("text link");
  expect(screen.getByText("text").tagName).toBe("EM");
  expect(screen.getByRole("link")).toHaveAttribute("rel", "noopener noreferrer");
  expect(container.querySelector("strong,code,s")).toBeNull();
});
