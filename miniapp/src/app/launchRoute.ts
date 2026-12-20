export interface LaunchRoute {
  companyId: string;
  ticketId: string | null;
}

export function parseLaunchRoute(pathname: string, search: string): LaunchRoute | null {
  throw new Error("parseLaunchRoute is not implemented");
}
