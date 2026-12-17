import { http, HttpResponse } from "msw";
import {
  mockAnalyticsSummary as summary,
  mockCSATDistribution,
  mockTicketVolume,
  mockOperatorPerformance,
} from "../data";

const minutes = (seconds: number | null) => seconds === null ? null : seconds / 60;

export const analyticsHandlers = [
  http.get("*/analytics/v1/overview", () => HttpResponse.json({
    metrics: {
      active_tickets: summary.activeTicketsCount,
      closed_tickets: summary.closedTicketsCount,
      avg_first_response_minutes: minutes(summary.avgFrtSeconds),
      avg_resolution_minutes: minutes(summary.avgTtrSeconds),
      sla_violations_count: summary.slaBreachesCount,
      sla_compliance_percent: summary.slaCompliancePercentage,
      csat: { average: summary.avgCsatRating },
    },
  })),
  http.get("*/analytics/v1/csat", () => HttpResponse.json({
    distribution: mockCSATDistribution.map(item => ({
      score: item.rating, count: item.count, share: item.percentage / 100,
    })),
  })),
  http.get("*/analytics/v1/timeseries", ({ request }) => {
    const closed = new URL(request.url).searchParams.get("status") === "closed";
    return HttpResponse.json({
      points: mockTicketVolume.map(point => ({
        bucket_start: point.timestamp, count: closed ? point.closedCount : point.createdCount,
      })),
    });
  }),
  http.get("*/analytics/v1/operators/stats", () => HttpResponse.json({
    items: mockOperatorPerformance.map(item => ({
      operator_id: item.operatorId, closed_tickets: item.closedTicketsCount,
      avg_first_response_minutes: minutes(item.avgFrtSeconds),
      sla_compliance_percent: item.slaCompliancePercentage, csat: item.avgCsat,
    })),
  })),
];
