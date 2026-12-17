import { http, HttpResponse } from "msw";
import type { Campaign } from "~/api/broadcasts";

const campaigns = new Map<string, Campaign>();

export const broadcastHandlers = [
  http.post("*/api/broadcasts", async ({ request }) => {
    const key = request.headers.get("Idempotency-Key");
    const { messageText } = await request.json() as { messageText: string };
    if (!key || !messageText?.trim()) return new HttpResponse(null, { status: 422 });
    const previous = campaigns.get(key);
    if (previous) {
      return previous.messageText === messageText
        ? HttpResponse.json(previous)
        : new HttpResponse(null, { status: 409 });
    }
    const campaign: Campaign = {
      id: crypto.randomUUID(), messageText, status: "completed",
      totalRecipients: 2, sentCount: 2, failedCount: 0,
    };
    campaigns.set(key, campaign);
    return HttpResponse.json(campaign, { status: 201 });
  }),
  http.get("*/api/broadcasts/:id", ({ params }) => {
    const campaign = Array.from(campaigns.values()).find(item => item.id === params.id);
    return campaign ? HttpResponse.json(campaign) : new HttpResponse(null, { status: 404 });
  }),
];
