/** HTTP boundary only. Calendar/business validation belongs to the local backend. */
export const TOOL_NAMES = [
  "list_items", "create_item", "create_weekly_series", "update_item", "cancel_item", "set_reminder",
] as const;

export type ToolName = typeof TOOL_NAMES[number];
export type BackendConfig = { backendUrl?: string; appTokenEnv?: string; timeoutMs?: number };

export class BackendClient {
  private baseUrl: string;
  private token: string;
  private timeoutMs: number;

  constructor(config: BackendConfig, environment: Record<string, string | undefined> = process.env) {
    const parsed = new URL(config.backendUrl ?? "http://127.0.0.1:8000");
    const loopback = ["127.0.0.1", "localhost", "[::1]"].includes(parsed.hostname);
    if (!["http:", "https:"].includes(parsed.protocol) || parsed.username || parsed.password || parsed.search || parsed.hash) {
      throw new Error("backendUrl must be an HTTP(S) URL without embedded credentials, query, or fragment.");
    }
    if (parsed.protocol === "http:" && !loopback) {
      throw new Error("Plain HTTP is allowed only on loopback. Use HTTPS or a local tunnel for another computer.");
    }
    this.baseUrl = parsed.toString().replace(/\/+$/, "");
    const envName = config.appTokenEnv ?? "APP_TOKEN";
    if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(envName)) throw new Error("Invalid appTokenEnv name.");
    this.token = environment[envName] ?? "";
    if (this.token.length < 24) throw new Error(`Set ${envName} to the same random token (at least 24 characters) used by the local backend.`);
    this.timeoutMs = config.timeoutMs ?? 15000;
    if (!Number.isInteger(this.timeoutMs) || this.timeoutMs < 1000 || this.timeoutMs > 60000) {
      throw new Error("timeoutMs must be an integer from 1000 to 60000.");
    }
  }

  async call(name: ToolName, args: Record<string, unknown>, signal?: AbortSignal): Promise<unknown> {
    if (!(TOOL_NAMES as readonly string[]).includes(name)) throw new Error("Unknown calendar tool.");
    const timeout = AbortSignal.timeout(this.timeoutMs);
    let response: Response;
    try {
      response = await fetch(`${this.baseUrl}/api/tools/${name}`, {
        method: "POST",
        headers: { "Authorization": `Bearer ${this.token}`, "Content-Type": "application/json" },
        body: JSON.stringify(args),
        redirect: "error",
        signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
      });
    } catch {
      throw new Error("Local calendar API did not confirm the request. Retry the identical request_id and arguments; do not claim it succeeded.");
    }
    let payload: unknown;
    try {
      payload = await response.json();
    } catch {
      throw new Error(`Local calendar API returned non-JSON (HTTP ${response.status}); completion is unconfirmed.`);
    }
    if (response.status !== 200 && response.status !== 201) {
      const obj = payload && typeof payload === "object" ? payload as Record<string, unknown> : {};
      const detail = String(obj.detail ?? obj.error ?? "Request rejected").split(this.token).join("[redacted]").slice(0, 600);
      throw new Error(`Local calendar API HTTP ${response.status}: ${detail}`);
    }
    return payload;
  }
}
