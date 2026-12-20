export interface LaunchRoute {
  companyId: string;
  ticketId: string | null;
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function parseLaunchRoute(pathname: string, search: string): LaunchRoute | null {
  const match = /^\/mini\/([^/]+)\/?$/.exec(pathname);
  if (!match || !UUID.test(match[1])) return null;

  const tickets = new URLSearchParams(search).getAll("ticket");
  const ticketId = tickets.length === 1 && UUID.test(tickets[0]) ? tickets[0] : null;

  return { companyId: match[1], ticketId };
}
