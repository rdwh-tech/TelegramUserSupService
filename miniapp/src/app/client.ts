import { createMiniappApi } from "../api/miniapp";
import { createTransport } from "../api/transport";
import { exampleFetch } from "../api/examples";
import { createSessionManager } from "./session";

export const examplesEnabled = import.meta.env.DEV && import.meta.env.VITE_MINIAPP_EXAMPLES === "true";

// One manager for the lifetime of the Mini App, including StrictMode effects.
export const session = createSessionManager({
  exchangeInitData: (companyId, initData, options) => miniappApi.exchangeInitData(companyId, initData, options),
});
export const miniappApi = createMiniappApi(createTransport(session, examplesEnabled ? exampleFetch : fetch));
