import { describe, expect, it } from "vitest";
import { getDownloadName, validateFiles } from "../src/features/attachments/files";
import { createFileOperation } from "../src/features/chat/outbox";

const sizeLimit = 20 * 1024 * 1024;
const file = (name = "file.pdf", size = 1) => new File([new Uint8Array(size)], name);

describe("Attachments", () => {
  it("accepts five files of exactly 20 MiB and supported extensions", () => {
    const maximum = file("report.PDF", sizeLimit);
    expect(validateFiles(Array(5).fill(maximum))).toBeNull();
    for (const extension of ["jpg", "jpeg", "png", "webp", "pdf", "docx", "txt", "zip"]) {
      expect(validateFiles([file(`test.${extension}`)])).toBeNull();
    }
  });

  it("rejects an empty selection, empty file, oversized file, unsupported extension and sixth file", () => {
    for (const files of [[], [file("empty.txt", 0)], [file("big.zip", sizeLimit + 1)], [file("script.exe")], Array(6).fill(file())]) {
      expect(validateFiles(files)).toEqual(expect.any(String));
    }
  });

  it("preserves file identities, order, text, cycle and key when repeating", () => {
    const files = [file("first.txt"), file("second.pdf")];
    const original = [...files];
    const operation = createFileOperation("ticket", 2, files, "  Привет\n");
    files.reverse();
    const retry = { ...operation, state: "retry" };
    expect(retry.files[0]).toBe(original[0]);
    expect(retry.files[1]).toBe(original[1]);
    expect(retry).toMatchObject({ ticketId: "ticket", cycle: 2, text: "  Привет\n", idempotencyKey: operation.idempotencyKey });
    expect(createFileOperation("ticket", 2, original, "").idempotencyKey).not.toBe(operation.idempotencyKey);
    expect(() => createFileOperation("ticket", 2, original, "👋".repeat(4001))).toThrow();
  });

  it("uses a safe server filename, including UTF-8 extended filenames", () => {
    expect(getDownloadName('attachment; filename="report.pdf"', "fallback.txt")).toBe("report.pdf");
    expect(getDownloadName("attachment; filename=old.txt; filename*=UTF-8''%D1%84%D0%B0%D0%B9%D0%BB.txt", "fallback.txt")).toBe("файл.txt");
    expect(getDownloadName('attachment; filename="../../report.pdf"', "fallback.txt")).toBe("report.pdf");
    expect(getDownloadName("attachment; filename*=UTF-8''%ZZ", "fallback.txt")).toBe("fallback.txt");
    expect(getDownloadName(null, "../fallback.txt")).toBe("fallback.txt");
  });
});
