import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { RichText } from "../src/ui/RichText";

afterEach(cleanup);

describe("RichText", () => {
  it("uses UTF-16 offsets after an emoji", () => {
    const { container } = render(<RichText text="👋 Привет" entities={[{ type: "bold", offset: 3, length: 6 }]} />);
    expect(container.textContent).toBe("👋 Привет");
    expect(container.querySelector("strong")?.textContent).toBe("Привет");
  });

  it("renders supported formatting and only HTTP(S) links", () => {
    const { container } = render(<RichText text="a b c d e f g" entities={[
      { type: "bold", offset: 0, length: 1 }, { type: "italic", offset: 2, length: 1 },
      { type: "strikethrough", offset: 4, length: 1 }, { type: "code", offset: 6, length: 1 },
      { type: "pre", offset: 8, length: 1 }, { type: "text_link", offset: 10, length: 1, url: "https://example.com" },
      { type: "text_link", offset: 12, length: 1, url: "javascript:alert(1)" },
    ]} />);
    expect(container.querySelector("em")?.textContent).toBe("b");
    expect(container.querySelector("s")?.textContent).toBe("c");
    expect(container.querySelector("code")?.textContent).toBe("d");
    expect(container.querySelector("pre")?.textContent).toBe("e");
    expect(screen.getByRole("link", { name: "f" }).getAttribute("href")).toBe("https://example.com");
    expect(screen.queryByRole("link", { name: "g" })).toBeNull();
  });

  it("renders literal HTML and Markdown and preserves text when entities are invalid or overlap", () => {
    const text = "<b>**abc**</b>";
    const { container } = render(<RichText text={text} entities={[
      { type: "bold", offset: 5, length: 3 }, { type: "italic", offset: 6, length: 2 },
      { type: "bold", offset: 99, length: 3 },
    ]} />);
    expect(container.textContent).toBe(text);
    expect(container.querySelector("b")).toBeNull();
    expect(container.querySelector("em")?.textContent).toBe("bc");
  });
});
