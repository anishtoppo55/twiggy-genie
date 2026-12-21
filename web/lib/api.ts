export const API_BASE = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000").replace(/\/$/, "");

export type Diet = "veg" | "jain" | "eggetarian" | "nonveg";
export const CITIES = ["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"] as const;
export const DIETS: Diet[] = ["veg", "jain", "eggetarian", "nonveg"];
export const ALLERGENS = ["peanut", "tree_nut", "gluten", "dairy", "soy", "egg", "shellfish"];

export type Profile = {
  user_id: string;
  email: string | null;
  name: string | null;
  address: string | null;
  city: string;
  diet: Diet;
  allergens: string[];
  default_budget_inr: number | null;
  is_eval: boolean;
  warnings: string[];
};

export type CartItem = {
  dish_id: string;
  name: string;
  unit_price_inr: number;
  quantity: number;
  line_total_inr: number;
  veg_type: string;
  allergens: string[];
};

export type Cart = {
  version: number;
  restaurant: { restaurant_id: string; name: string; is_open_now: boolean } | null;
  items: CartItem[];
  total_inr: number;
  eta_minutes: number | null;
  max_total_inr: number | null;
  warnings: { code: string; message: string }[];
  group?: { invite_code: string; member_count: number } | null;
};

export type GroupMember = { name: string; role: "owner" | "member"; diet: Diet; allergens: string[]; is_you: boolean };

export type Group = {
  invite_code: string;
  status: "open" | "ordered" | "disbanded";
  role: "owner" | "member";
  members: GroupMember[];
  max_members: number;
  restrictions: { veg_types_allowed: string[]; jain_only: boolean; allergens_excluded: string[] };
  cart: Cart | null;
  order: { order_id: string | null; status: string; total_inr: number; placed_at: string } | null;
  can_checkout: boolean;
};

export type MenuItem = { dish_id: string; name: string; price_inr: number; veg_type: string; allergens: string[] };
export type GroupMenu = { restaurant: { restaurant_id: string; name: string } | null; items: MenuItem[];
  message?: string };

export type Preview = {
  preview_id: string;
  stage: "preview" | "high_value";
  cart_version?: number;
  restaurant?: { name: string };
  items?: CartItem[];
  total_inr: number;
  eta_minutes?: number;
  requires_high_value_approval: boolean;
  warnings?: { code: string; message: string }[];
  expires_at?: string;
};

export type Order = {
  order_id: string;
  status: string;
  restaurant: { name: string };
  items: { dish_id: string; name: string; quantity: number; line_total_inr: number }[];
  total_inr: number;
  eta_minutes: number;
  placed_at: string;
  cancelable: boolean;
  timeline: { status: string; at: string }[];
};

export type TraceEntry = { tool: string; args: Record<string, unknown>; ok: boolean; error_code: string | null;
  by: string; ms: number };

export type GenieReply = {
  conversation_id: string;
  kind: "clarify" | "recommend" | "preview" | "high_value_confirm" | "placed" | "refuse" | "info" | "error";
  text: string;
  cart: Cart | null;
  preview: Preview | null;
  order: Order | null;
  trace: TraceEntry[];
  latency_ms: number;
};

export type StreamEvent =
  | { event: "tool_start"; data: { index: number; tool: string; args: Record<string, unknown>; by: string } }
  | { event: "tool_end"; data: { index: number; tool: string; by: string; ok: boolean; error_code: string | null;
      ms: number; summary: string } }
  | { event: "token"; data: { text: string } }
  | { event: "final"; data: GenieReply & { ok: boolean; error_code?: string } };

export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string) {
    super(message);
  }
}

const TOKEN_KEY = "twiggy.token";
export const tokenStore = {
  get: () => (typeof window === "undefined" ? null : window.localStorage.getItem(TOKEN_KEY)),
  set: (t: string) => window.localStorage.setItem(TOKEN_KEY, t),
  clear: () => window.localStorage.removeItem(TOKEN_KEY),
};

export async function api<T>(path: string, init: RequestInit & { json?: unknown } = {}): Promise<T> {
  const headers: Record<string, string> = { ...(init.headers as Record<string, string>) };
  const token = tokenStore.get();
  if (token) headers.Authorization = `Bearer ${token}`;
  if (init.json !== undefined) headers["Content-Type"] = "application/json";
  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers,
    body: init.json !== undefined ? JSON.stringify(init.json) : init.body,
  });
  const body = await res.json().catch(() => ({}));
  return checked<T>(res, body);
}

function checked<T>(res: Response, body: { ok?: boolean; error_code?: string; message?: string }): T {
  if (!res.ok || body.ok === false) {
    throw new ApiError(res.status, body.error_code || "HTTP_ERROR", body.message || `Request failed (${res.status})`);
  }
  return body as T;
}

/** Parses an SSE body into {event, data} objects; keep-alive comments are skipped. */
async function* sseEvents(body: NonNullable<Response["body"]>): AsyncGenerator<{ event: string; data: unknown }> {
  const reader = body.pipeThrough(new TextDecoderStream()).getReader();
  let buf = "";
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (value) buf += value.replace(/\r\n?/g, "\n");
      let sep: number;
      while ((sep = buf.indexOf("\n\n")) >= 0) {
        const block = buf.slice(0, sep);
        buf = buf.slice(sep + 2);
        let event = "message";
        const data: string[] = [];
        for (const line of block.split("\n")) {
          if (line.startsWith("event:")) event = line.slice(6).trim();
          else if (line.startsWith("data:")) data.push(line.slice(5).replace(/^ /, ""));
        }
        if (data.length) yield { event, data: JSON.parse(data.join("\n")) };
      }
      if (done) return;
    }
  } finally {
    reader.releaseLock();
  }
}

/** GET /api/orders/{id}/events: calls onOrder with the snapshot and every pushed status change. Resolves when the
 * server ends the stream (the order reached DELIVERED or CANCELLED, or the connection dropped). */
export async function watchOrder(orderId: string, onOrder: (o: Order) => void, signal: AbortSignal): Promise<void> {
  const token = tokenStore.get();
  const res = await fetch(`${API_BASE}/api/orders/${encodeURIComponent(orderId)}/events`, {
    headers: { Accept: "text/event-stream", ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    signal,
  });
  if (!res.ok || !res.body) {
    checked(res, await res.json().catch(() => ({})));
    throw new ApiError(res.status, "HTTP_ERROR", `Request failed (${res.status})`);
  }
  for await (const e of sseEvents(res.body)) {
    if (e.event === "snapshot" || e.event === "status") onOrder(e.data as Order);
  }
}

/** POST /api/genie/chat/stream: calls onEvent for each SSE event and resolves with the final reply. */
export async function streamChat(json: { message: string; conversation_id: string | null },
                                 onEvent: (e: StreamEvent) => void): Promise<GenieReply> {
  const token = tokenStore.get();
  const res = await fetch(`${API_BASE}/api/genie/chat/stream`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream",
               ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    body: JSON.stringify(json),
  });
  if (!res.ok || !res.body) {
    checked(res, await res.json().catch(() => ({})));
    throw new ApiError(res.status, "HTTP_ERROR", `Request failed (${res.status})`);
  }
  let final: GenieReply | null = null;
  for await (const raw of sseEvents(res.body)) {
    const e = raw as StreamEvent;
    if (e.event === "final") final = checked<GenieReply>(res, e.data);
    onEvent(e);
  }
  if (!final) throw new ApiError(res.status, "STREAM_ENDED", "The connection closed before Genie finished.");
  return final;
}

export const inr = (n: number | null | undefined) => (n == null ? "—" : `₹${n.toLocaleString("en-IN")}`);
