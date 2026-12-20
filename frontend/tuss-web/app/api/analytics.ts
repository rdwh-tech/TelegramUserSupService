import { apiClient } from "./client";
import { companyApi } from "./company";
import type {
  AnalyticsSummary, AnalyticsFilter, CSATDistributionItem,
  TicketVolumePoint, OperatorPerformanceItem,
} from "~/types/analytics";

interface Metrics {
  active_tickets: number | null;
  closed_tickets: number | null;
  avg_first_response_minutes: number | null;
  avg_resolution_minutes: number | null;
  sla_violations_count: number | null;
  sla_compliance_percent: number | null;
  csat: { average: number | null };
}

interface OperatorStats {
  operator_id: string;
  closed_tickets: number;
  avg_first_response_minutes: number | null;
  sla_compliance_percent: number | null;
  csat: { average: number } | null;
}

function report<T>(path: string, filter: Partial<AnalyticsFilter> = {}, extra = {}) {
  const to = filter.endDate ?? new Date().toISOString();
  const from = filter.startDate ?? new Date(Date.parse(to) - 30 * 86400000).toISOString();
  return apiClient.get<T>(path, {
    baseURL: "/analytics/v1",
    params: { from, to, operator_id: filter.operatorId, ...extra },
  });
}

function seconds(minutes: number | null) {
  return minutes == null ? null : Math.round(minutes * 60);
}

export const analyticsApi = {
  async getSummary(filter?: Partial<AnalyticsFilter>): Promise<AnalyticsSummary> {
    const { data: { metrics } } = await report<{ metrics: Metrics }>("/overview", filter);
    return {
      activeTicketsCount: metrics.active_tickets ?? 0,
      closedTicketsCount: metrics.closed_tickets ?? 0,
      avgFrtSeconds: seconds(metrics.avg_first_response_minutes),
      avgTtrSeconds: seconds(metrics.avg_resolution_minutes),
      slaBreachesCount: metrics.sla_violations_count ?? 0,
      slaCompliancePercentage: metrics.sla_compliance_percent,
      avgCsatRating: metrics.csat.average,
    };
  },

  async getCSATDistribution(filter?: Partial<AnalyticsFilter>): Promise<CSATDistributionItem[]> {
    type Score = { score: CSATDistributionItem["rating"]; count: number; share: number };
    const { data } = await report<{ distribution: Score[] }>("/csat", filter);
    return data.distribution.map(({ score, count, share }) => ({
      rating: score, count, percentage: Math.round(share * 10000) / 100,
    }));
  },

  async getTicketVolume(filter?: Partial<AnalyticsFilter>): Promise<TicketVolumePoint[]> {
    type Series = { points: { bucket_start: string; count: number }[] };
    const params = { metric: "tickets_created", granularity: "day" };
    // Both series group by creation date. The second counts currently closed tickets.
    const [all, closed] = await Promise.all([
      report<Series>("/timeseries", filter, params),
      report<Series>("/timeseries", filter, { ...params, status: "closed" }),
    ]);
    const counts = new Map(closed.data.points.map(p => [p.bucket_start, p.count]));
    return all.data.points.map(({ bucket_start, count }) => ({
      timestamp: bucket_start, createdCount: count, closedCount: counts.get(bucket_start) ?? 0,
    }));
  },

  async getOperatorPerformance(filter?: Partial<AnalyticsFilter>): Promise<OperatorPerformanceItem[]> {
    const [{ data }, staff] = await Promise.all([
      report<{ items: OperatorStats[] }>("/operators/stats", {
        startDate: filter?.startDate, endDate: filter?.endDate,
      }),
      companyApi.getStaff(),
    ]);
    const members = new Map(staff.map(member => [member.id, member]));
    return data.items.flatMap(item => {
      const member = members.get(item.operator_id);
      if (!member) return [];
      return [{
        operatorId: item.operator_id, fullName: member.fullName, login: member.login,
        role: member.role, closedTicketsCount: item.closed_tickets,
        avgFrtSeconds: seconds(item.avg_first_response_minutes),
        avgCsat: item.csat?.average ?? null, slaCompliancePercentage: item.sla_compliance_percent,
      }];
    });
  },
};

interface RawStats{
 accepted:number;skipped:number;expired:number;cancelled:number
 acceptance_rate:number|null;median_accept_seconds:number|null;median_queue_seconds:number|null
}
function mapStats(s:RawStats){
 return {accepted:s.accepted,skipped:s.skipped,expired:s.expired,cancelled:s.cancelled,acceptanceRate:s.acceptance_rate,medianAcceptSeconds:s.median_accept_seconds,medianQueueSeconds:s.median_queue_seconds}
}
export type DispatchStats=ReturnType<typeof mapStats>
export async function getDispatchReport(filter:Partial<AnalyticsFilter>,level?:string){
 const {data}=await report<{total:RawStats;rows:{operator_id:string;level:string;stats:RawStats}[]}>("/dispatch",filter,{level})
 return {total:mapStats(data.total),rows:data.rows.map(row=>({operatorId:row.operator_id,level:row.level,stats:mapStats(row.stats)}))}
}
