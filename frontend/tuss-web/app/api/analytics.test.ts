import { companyApi } from "./company";
import { expect, it, vi } from "vitest";
import { analyticsApi } from "./analytics";
import { apiClient } from "./client";

it("maps SLA dashboard fields, units and period parameters", async () => {
  const get = vi.spyOn(apiClient, "get").mockResolvedValueOnce({ data: { metrics: {
    active_tickets: null, closed_tickets: 2, avg_first_response_minutes: 1.5,
    avg_resolution_minutes: null, sla_violations_count: 0,
    sla_compliance_percent: 100, csat: { average: 4.5 },
  } } }).mockResolvedValueOnce({ data: { distribution: [{ score: 5, count: 1, share: 0.5 }] } });
  try {
    const filter = { startDate: "2026-12-01T00:00:00Z", endDate: "2026-12-02T00:00:00Z", operatorId: "op" };
    expect(await analyticsApi.getSummary(filter)).toMatchObject({
      activeTicketsCount: 0, closedTicketsCount: 2, avgFrtSeconds: 90, avgTtrSeconds: null,
    });
    expect(get).toHaveBeenCalledWith("/overview", {
      baseURL: "/analytics/v1",
      params: { from: filter.startDate, to: filter.endDate, operator_id: "op" },
    });
    expect(await analyticsApi.getCSATDistribution(filter)).toEqual([{ rating: 5, count: 1, percentage: 50 }]);
  } finally {
    get.mockRestore();
  }
});

it("extracts numeric operator averages and preserves missing ratings", async () => {
  const members = ["rated", "unrated"].map(id => ({
    id, fullName: id, login: id, role: "operator_l1" as const, createdAt: "2026-12-01",
  }));
  const staff = vi.spyOn(companyApi, "getStaff").mockResolvedValue(members);
  const get = vi.spyOn(apiClient, "get").mockResolvedValue({ data: { items: [
    { operator_id: "rated", csat: { average: 1, rated_count: 1, positive_percent: 0 } },
    { operator_id: "unrated", csat: null },
  ] } });
  try {
    const rows = await analyticsApi.getOperatorPerformance();
    expect(rows.map(row => row.avgCsat)).toEqual([1, null]);
  } finally {
    staff.mockRestore();
    get.mockRestore();
  }
});
