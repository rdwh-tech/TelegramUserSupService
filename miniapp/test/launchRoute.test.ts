import { describe, expect, it } from "vitest";
import { parseLaunchRoute } from "../src/app/launchRoute";

const companyId = "a0b1c2d3-0123-4567-89ab-cdef01234567";
const ticketId = "12345678-9abc-4def-8123-456789abcdef";

describe("parseLaunchRoute", () => {
  it("opens the home page with a valid company UUID", () => {
    expect(parseLaunchRoute(`/mini/${companyId}`, "")).toEqual({ companyId, ticketId: null });
  });

  it("accepts a ticket UUID in a direct link", () => {
    expect(parseLaunchRoute(`/mini/${companyId}`, `?ticket=${ticketId}`)).toEqual({ companyId, ticketId });
  });

  it.each(["/mini/", "/mini/invalid", `/mini/${companyId}/extra`, `/other/${companyId}`])(
    "rejects an invalid company route: %s",
    (pathname) => expect(parseLaunchRoute(pathname, `?ticket=${ticketId}`)).toBeNull(),
  );

  it.each(["?ticket=invalid", "?ticket=", `?ticket=${ticketId}&ticket=invalid`])(
    "opens home for an invalid or ambiguous ticket: %s",
    (search) => expect(parseLaunchRoute(`/mini/${companyId}`, search)).toEqual({ companyId, ticketId: null }),
  );
});
