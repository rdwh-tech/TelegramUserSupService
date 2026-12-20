import { Fragment, type ReactNode } from "react";
import { Box, Link } from "@mui/material";
import type { Entity, RichText as RichTextValue } from "../api/types";

function isBoundary(text: string, offset: number): boolean {
  // An invalid entity must not split the two UTF-16 units of a surrogate pair.
  const previous = text.charCodeAt(offset - 1);
  const next = text.charCodeAt(offset);
  return !(previous >= 0xd800 && previous <= 0xdbff && next >= 0xdc00 && next <= 0xdfff);
}

function safeLink(url?: string): string | undefined {
  if (typeof url !== "string" || url.length > 2048 || !/^https?:\/\//i.test(url)) return;
  try {
    const parsed = new URL(url);
    if (parsed.protocol === "http:" || parsed.protocol === "https:") return url;
  } catch {
    // Invalid URLs remain visible as ordinary text.
  }
}

function formatSegment(text: string, entities: Entity[]): ReactNode {
  const types = new Set(entities.map(({ type }) => type));
  let content: ReactNode = text;
  if (types.has("bold")) content = <strong>{content}</strong>;
  if (types.has("italic")) content = <em>{content}</em>;
  if (types.has("strikethrough")) content = <s>{content}</s>;
  if (types.has("pre")) {
    content = <Box component="pre" sx={{ display: "inline", m: 0, whiteSpace: "pre-wrap", overflowWrap: "anywhere", fontFamily: "monospace" }}>{content}</Box>;
  } else if (types.has("code")) {
    content = <code>{content}</code>;
  }
  const href = entities.filter(({ type }) => type === "text_link").map(({ url }) => safeLink(url)).find(Boolean);
  if (href) content = <Link href={href} target="_blank" rel="noopener noreferrer">{content}</Link>;
  return content;
}

// Keep this interface independent of the screen until the shared panel component ships.
export function RichText({ text, entities }: RichTextValue) {
  const valid = entities.filter((entity) => {
    if (!entity || typeof entity !== "object") return false;
    const { offset, length } = entity;
    return Number.isSafeInteger(offset) && Number.isSafeInteger(length) && offset >= 0 && length >= 1 &&
      offset + length <= text.length && isBoundary(text, offset) && isBoundary(text, offset + length);
  });
  const boundaries = [...new Set([0, text.length, ...valid.flatMap(({ offset, length }) => [offset, offset + length])])].sort((a, b) => a - b);

  return (
    <Box sx={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere", minWidth: 0 }}>
      {boundaries.slice(0, -1).map((start, index) => {
        const end = boundaries[index + 1];
        const active = valid.filter(({ offset, length }) => offset <= start && offset + length >= end);
        return <Fragment key={start}>{formatSegment(text.slice(start, end), active)}</Fragment>;
      })}
    </Box>
  );
}
