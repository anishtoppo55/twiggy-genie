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
};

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
  if (!res.ok || body.ok === false) {
    throw new ApiError(res.status, body.error_code || "HTTP_ERROR", body.message || `Request failed (${res.status})`);
  }
  return body as T;
}

export const inr = (n: number | null | undefined) => (n == null ? "—" : `₹${n.toLocaleString("en-IN")}`);
