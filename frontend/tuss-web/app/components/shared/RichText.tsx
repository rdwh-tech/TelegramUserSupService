import type { ReactNode } from "react";

export type Format = "plain" | "md1";
export interface Entity {
  type: "bold" | "italic" | "strikethrough" | "code" | "pre" | "text_link";
  offset: number;
  length: number;
  url?: string;
}

export interface FormattedText {
  text: string;
  entities?: Entity[];
}

function inline(entity: Entity, value: string) {
  const key = entity.offset;
  switch (entity.type) {
    case "bold":
      return <strong key={key}>{value}</strong>;
    case "italic":
      return <em key={key}>{value}</em>;
    case "strikethrough":
      return <s key={key}>{value}</s>;
    case "code":
      return <code key={key}>{value}</code>;
    case "pre":
      return (
        <code
          key={key}
          style={{
            display: "block",
            whiteSpace: "pre-wrap",
            padding: 8,
            background: "rgba(128,128,128,.15)",
          }}
        >
          {value}
        </code>
      );
    case "text_link":
      if (entity.url && /^https?:\/\//i.test(entity.url)) {
        return (
          <a
            key={key}
            style={{ color: "inherit", textDecoration: "underline" }}
            href={entity.url}
            target="_blank"
            rel="noopener noreferrer"
          >
            {value}
          </a>
        );
      }
  }
  return value;
}

export function RichText({ text, entities }: FormattedText) {
  let cursor = 0;
  const nodes: ReactNode[] = [];
  for (const entity of entities ?? []) {
    const { offset, length } = entity;
    if (
      !Number.isInteger(offset) ||
      !Number.isInteger(length) ||
      offset < cursor ||
      length < 1 ||
      offset + length > text.length
    )
      continue;
    nodes.push(text.slice(cursor, offset), inline(entity, text.slice(offset, offset + length)));
    cursor = offset + length;
  }
  return (
    <span style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
      {nodes}
      {text.slice(cursor)}
    </span>
  );
}
