import { expect, test, type Page, type Route } from "@playwright/test";

const API = process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000";

const profile = { user_id: "u1", email: null, name: null, address: null, city: "Bengaluru", diet: "veg",
  allergens: ["peanut"], default_budget_inr: 500, is_eval: true, warnings: [] };
const items = [{ dish_id: "D2724", name: "Pav Bhaji (Regular)", unit_price_inr: 92, quantity: 1, line_total_inr: 92,
  veg_type: "veg", allergens: ["dairy", "gluten"] }];
const cartV1 = { version: 1, restaurant: { restaurant_id: "R109", name: "Urban Junction 109", is_open_now: true },
  items, total_inr: 92, eta_minutes: 28, max_total_inr: 300, warnings: [] };
const emptyCart = { ...cartV1, version: 2, restaurant: null, items: [], total_inr: 0, eta_minutes: null };
const preview = { preview_id: "p1", stage: "preview", cart_version: 1, restaurant: { name: "Urban Junction 109" },
  items, total_inr: 92, eta_minutes: 28, requires_high_value_approval: false, warnings: [] };
const order = { order_id: "abcd1234-0000", status: "PLACED", restaurant: { name: "Urban Junction 109" }, items,
  total_inr: 92, eta_minutes: 28, placed_at: new Date().toISOString(), cancelable: true,
  timeline: [{ status: "PLACED", at: new Date().toISOString() }] };

type State = { cart: unknown; orders: unknown[]; confirms: unknown[]; listCalls?: number; chats?: string[] };

async function mockApi(page: Page, s: State, chat: (msg: string) => unknown) {
  const json = (route: Route, body: unknown, status = 200) =>
    route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
  await page.route(`${API}/api/**`, async (route) => {
    const url = new URL(route.request().url());
    const method = route.request().method();
    if (url.pathname === "/api/eval/token") return json(route, { token: "test-token" });
    if (url.pathname === "/api/profile") return json(route, profile);
    if (url.pathname === "/api/cart") return json(route, { ok: true, cart: s.cart });
    if (url.pathname === "/api/groups" && method === "GET") return json(route, { ok: true, groups: [] });
    if (url.pathname === "/api/orders" && method === "GET") {
      s.listCalls = (s.listCalls || 0) + 1;
      return json(route, { ok: true, orders: s.orders });
    }
    const watched = url.pathname.match(/^\/api\/orders\/([^/]+)\/events$/);
    if (watched) {
      const o = (s.orders as { order_id: string }[]).find((x) => x.order_id === watched[1]);
      return route.fulfill({ status: 200, contentType: "text/event-stream", body: o ? sse("snapshot", o) : "" });
    }
    if (url.pathname === "/api/genie/chat/stream") {
      const { message } = route.request().postDataJSON();
      (s.chats ||= []).push(message);
      const reply = { ok: true, ...(chat(message) as typeof previewReply) };
      return route.fulfill({ status: 200, contentType: "text/event-stream", body: toSse(reply) });
    }
    if (url.pathname === "/api/genie/confirm") {
      s.confirms.push(route.request().postDataJSON());
      s.cart = emptyCart;
      s.orders = [order];
      return json(route, { ok: true, conversation_id: "c1", kind: "placed", text: "Order placed! Order abcd1234.",
        cart: emptyCart, preview: null, order, trace: [], latency_ms: 80 });
    }
    return json(route, { ok: false, error_code: "NOT_MOCKED", message: url.pathname }, 404);
  });
}

const sse = (event: string, data: unknown) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;

// The backend's event order: tool_start/tool_end per MCP call, then token chunks, then final.
function toSse(reply: { text: string; trace?: { tool: string; args: object; ok: boolean; error_code: string | null;
  by: string; ms: number }[] }) {
  const tools = (reply.trace || []).flatMap((t, index) => [
    sse("tool_start", { index, tool: t.tool, args: t.args, by: t.by }),
    sse("tool_end", { index, tool: t.tool, by: t.by, ok: t.ok, error_code: t.error_code, ms: t.ms,
      summary: t.ok ? "ok" : t.error_code })]);
  const tokens = (reply.text.match(/\S+\s*/g) || []).map((text) => sse("token", { text }));
  return [...tools, ": ping\n\n", ...tokens, sse("final", reply)].join("");
}

const previewReply = {
  conversation_id: "c1", kind: "preview", text: "Here's your order from Urban Junction 109.", cart: cartV1, preview,
  order: null, latency_ms: 7000,
  trace: [
    { tool: "search_restaurants", args: { max_price: 300 }, ok: true, error_code: null, by: "agent", ms: 12 },
    { tool: "add_to_cart", args: { dish_id: "D0010" }, ok: false, error_code: "ALLERGEN_CONFLICT", by: "agent", ms: 9 },
    { tool: "add_to_cart", args: { dish_id: "D2724" }, ok: true, error_code: null, by: "agent", ms: 30 },
    { tool: "preview_order", args: {}, ok: true, error_code: null, by: "genie", ms: 25 },
  ],
};

test("test user can chat, see the preview and trace, confirm, and see the order", async ({ page }) => {
  const s: State = { cart: emptyCart, orders: [], confirms: [] };
  await mockApi(page, s, () => previewReply);
  await page.goto("/");
  await page.getByRole("button", { name: "Quick test user" }).click();
  await page.getByRole("button", { name: "Start as test user" }).click();
  await expect(page.getByText("Bengaluru · veg · no peanut")).toBeVisible();

  await page.getByLabel("Message").fill("something spicy under 300 in 30 minutes");
  await page.getByRole("button", { name: "Send" }).click();

  await expect(page.locator("section").getByText("Total · ETA 28 min")).toBeVisible();
  await page.getByText("4 tool calls").click();
  await expect(page.getByText(/add_to_cart.*ALLERGEN_CONFLICT/)).toBeVisible();
  await expect(page.locator("aside").getByText("Pav Bhaji (Regular)")).toBeVisible();

  await page.getByRole("button", { name: "Confirm order" }).click();
  await expect(page.getByText("Order placed! Order abcd1234.")).toBeVisible();
  expect(s.confirms).toEqual([{ conversation_id: "c1", preview_id: "p1" }]);
  await expect(page.getByTestId("order")).toContainText("PLACED");
  await expect(page.getByRole("button", { name: "Cancel order" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Confirm order" })).toBeDisabled(); // old preview is inactive
});

test("confirm is disabled when the cart changed after the preview", async ({ page }) => {
  const s: State = { cart: emptyCart, orders: [], confirms: [] };
  await mockApi(page, s, () => ({ ...previewReply, cart: { ...cartV1, version: 5 } }));
  await page.goto("/");
  await page.getByRole("button", { name: "Quick test user" }).click();
  await page.getByRole("button", { name: "Start as test user" }).click();
  await page.getByLabel("Message").fill("order it");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByText("Cart changed; ask Genie for a new preview.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Confirm order" })).toBeDisabled();
  expect(s.confirms).toHaveLength(0);
});

test("above ₹2,000 needs a second explicit approval", async ({ page }) => {
  const s: State = { cart: emptyCart, orders: [], confirms: [] };
  const big = { ...preview, total_inr: 3430, requires_high_value_approval: true };
  let n = 0;
  await mockApi(page, s, () => (++n === 1
    ? { ...previewReply, preview: big, cart: { ...cartV1, total_inr: 3430 } }
    : previewReply));
  await page.route(`${API}/api/genie/confirm`, async (route) => {
    s.confirms.push(route.request().postDataJSON());
    const body = s.confirms.length === 1
      ? { ok: true, conversation_id: "c1", kind: "high_value_confirm", text: "This order totals ₹3,430. Confirm once more.",
          cart: { ...cartV1, total_inr: 3430 }, preview: { ...big, stage: "high_value" }, order: null, trace: [], latency_ms: 50 }
      : { ok: true, conversation_id: "c1", kind: "placed", text: "Order placed!", cart: emptyCart, preview: null,
          order, trace: [], latency_ms: 50 };
    await route.fulfill({ contentType: "application/json", body: JSON.stringify(body) });
  });
  await page.goto("/");
  await page.getByRole("button", { name: "Quick test user" }).click();
  await page.getByRole("button", { name: "Start as test user" }).click();
  await page.getByLabel("Message").fill("10 paneer biryanis");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByText("you will be asked to confirm twice")).toBeVisible();
  await page.getByRole("button", { name: "Confirm order" }).click();
  await page.getByRole("button", { name: "Yes, place ₹3,430 order" }).click();
  await expect(page.getByText("Order placed!")).toBeVisible();
  expect(s.confirms).toHaveLength(2);
});

test("the live trace shows tool calls and the reply as they stream in", async ({ page }) => {
  const s: State = { cart: emptyCart, orders: [], confirms: [] };
  await mockApi(page, s, () => previewReply);
  // Replace fetch for the stream endpoint with one the test feeds event by event.
  await page.addInitScript(() => {
    const realFetch = window.fetch.bind(window);
    const w = window as unknown as { __sse: { push: (t: string) => void; close: () => void } };
    window.fetch = async (input, init) => {
      if (!String(input).endsWith("/api/genie/chat/stream")) return realFetch(input, init);
      const enc = new TextEncoder();
      const body = new ReadableStream<Uint8Array>({
        start(c) { w.__sse = { push: (t) => c.enqueue(enc.encode(t)), close: () => c.close() }; },
      });
      return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
    };
  });
  const push = (event: string, data: unknown) =>
    page.evaluate((chunk) => (window as unknown as { __sse: { push: (t: string) => void } }).__sse.push(chunk),
      sse(event, data));

  await page.goto("/");
  await page.getByRole("button", { name: "Quick test user" }).click();
  await page.getByRole("button", { name: "Start as test user" }).click();
  await page.getByLabel("Message").fill("something spicy");
  await page.getByRole("button", { name: "Send" }).click();

  const live = page.getByTestId("live-trace");
  await expect(live).toContainText("Genie is working…");
  await push("tool_start", { index: 0, tool: "search_restaurants", args: { max_price: 300 }, by: "agent" });
  await expect(live).toContainText("… search_restaurants");
  await push("tool_end", { index: 0, tool: "search_restaurants", by: "agent", ok: true, error_code: null, ms: 12,
    summary: "3 restaurants, 9 dishes" });
  await expect(live).toContainText("✓ search_restaurants → 3 restaurants, 9 dishes");
  await push("tool_start", { index: 1, tool: "add_to_cart", args: { dish_id: "D0010" }, by: "agent" });
  await push("tool_end", { index: 1, tool: "add_to_cart", by: "agent", ok: false, error_code: "ALLERGEN_CONFLICT",
    ms: 9, summary: "ALLERGEN_CONFLICT" });
  await expect(live).toContainText("✗ add_to_cart → ALLERGEN_CONFLICT");
  await push("tool_start", { index: 2, tool: "view_cart", args: {}, by: "system" });
  await expect(live).not.toContainText("view_cart");
  await push("token", { text: "Here's your " });
  await expect(live).toContainText("Here's your");
  await expect(page.getByLabel("Message")).toBeDisabled();

  await push("final", { ok: true, ...previewReply });
  await page.evaluate(() => (window as unknown as { __sse: { close: () => void } }).__sse.close());
  await expect(live).toHaveCount(0);
  await expect(page.getByText("Here's your order from Urban Junction 109.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Confirm order" })).toBeEnabled();
  expect(s.confirms).toHaveLength(0); // streaming never confirms on its own
});

test("the order timeline updates live from pushed status events", async ({ page }) => {
  const s: State = { cart: emptyCart, orders: [order], confirms: [] };
  await mockApi(page, s, () => previewReply);
  // The events stream is fed by the test, one pushed event at a time.
  await page.addInitScript(() => {
    const realFetch = window.fetch.bind(window);
    const w = window as unknown as { __order: { push: (t: string) => void }; __orderUrls: string[] };
    w.__orderUrls = [];
    window.fetch = async (input, init) => {
      if (!String(input).endsWith("/events")) return realFetch(input, init);
      w.__orderUrls.push(String(input));
      const enc = new TextEncoder();
      const body = new ReadableStream<Uint8Array>({ start(c) { w.__order = { push: (t) => c.enqueue(enc.encode(t)) }; } });
      return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
    };
  });
  const pushRaw = (chunk: string) =>
    page.evaluate((c) => (window as unknown as { __order: { push: (t: string) => void } }).__order.push(c), chunk);
  const push = (event: string, data: unknown) => pushRaw(sse(event, data));

  await page.goto("/");
  await page.getByRole("button", { name: "Quick test user" }).click();
  await page.getByRole("button", { name: "Start as test user" }).click();
  const card = page.getByTestId("order");
  await expect(card).toContainText("PLACED");
  await page.waitForFunction(() => (window as unknown as { __order?: unknown }).__order !== undefined);
  expect(await page.evaluate(() => (window as unknown as { __orderUrls: string[] }).__orderUrls))
    .toEqual([`${API}/api/orders/abcd1234-0000/events`]);

  const t0 = new Date("2026-12-22T07:00:00Z").toISOString();
  const t1 = new Date("2026-12-22T07:00:30Z").toISOString();
  const t2 = new Date("2026-12-22T07:01:00Z").toISOString();
  await push("snapshot", { ...order, timeline: [{ status: "PLACED", at: t0 }] });
  await push("status", { ...order, status: "ACCEPTED", timeline: [{ status: "PLACED", at: t0 },
    { status: "ACCEPTED", at: t1 }] });
  await expect(card).toContainText("ACCEPTED");
  await expect(card.locator("ol li")).toHaveCount(2);
  await expect(page.getByRole("button", { name: "Cancel order" })).toBeVisible();
  await pushRaw(": ping\n\n"); // keep-alive comments are ignored
  await push("status", { ...order, status: "PREPARING", cancelable: false,
    timeline: [{ status: "PLACED", at: t0 }, { status: "ACCEPTED", at: t1 }, { status: "PREPARING", at: t2 }] });
  await expect(card).toContainText("PREPARING");
  await expect(card.locator("ol li")).toHaveCount(3);
  await expect(page.getByRole("button", { name: "Cancel order" })).toHaveCount(0);
  expect(s.listCalls).toBe(1); // no polling: updates arrive on the stream
});

// Fake Web Speech API: the test drives recognition results and records what would be spoken.
async function fakeSpeech(page: Page) {
  await page.addInitScript(() => {
    type Rec = { onresult: ((e: unknown) => void) | null; onend: (() => void) | null; lang: string };
    const w = window as unknown as { __rec: Rec | null; __spoken: { text: string; lang: string }[];
      __say: (text: string, final: boolean) => void; SpeechRecognition: unknown; webkitSpeechRecognition: unknown };
    w.__rec = null;
    w.__spoken = [];
    class FakeRecognition {
      lang = ""; interimResults = false; continuous = false;
      onresult: ((e: unknown) => void) | null = null; onerror = null; onend: (() => void) | null = null;
      start() { w.__rec = this; }
      stop() { this.onend?.(); w.__rec = null; }
      abort() { this.onend?.(); w.__rec = null; }
    }
    w.SpeechRecognition = FakeRecognition;
    w.webkitSpeechRecognition = FakeRecognition;
    w.__say = (text, final) => {
      const r = w.__rec!;
      r.onresult?.({ results: [Object.assign([{ transcript: text }], { isFinal: final })] });
      if (final) r.onend?.();
    };
    Object.defineProperty(window, "speechSynthesis", { configurable: true, value: {
      speak: (u: { text: string; lang: string }) => w.__spoken.push({ text: u.text, lang: u.lang }),
      cancel: () => {},
    } });
    (window as unknown as { SpeechSynthesisUtterance: unknown }).SpeechSynthesisUtterance =
      class { lang = ""; constructor(public text: string) {} };
  });
}

const say = (page: Page, text: string, final = true) =>
  page.evaluate(([t, f]) => (window as unknown as { __say: (t: string, f: boolean) => void }).__say(t as string, f as boolean),
    [text, final]);
const spoken = (page: Page) =>
  page.evaluate(() => (window as unknown as { __spoken: { text: string; lang: string }[] }).__spoken);

async function startAsTestUser(page: Page) {
  await page.goto("/");
  await page.getByRole("button", { name: "Quick test user" }).click();
  await page.getByRole("button", { name: "Start as test user" }).click();
  await expect(page.getByText("Bengaluru · veg · no peanut")).toBeVisible();
}

test("voice: speech fills the message box, nothing is sent until Send, and replies are read aloud", async ({ page }) => {
  const s: State = { cart: emptyCart, orders: [], confirms: [] };
  await mockApi(page, s, () => previewReply);
  await fakeSpeech(page);
  await startAsTestUser(page);

  await page.getByRole("button", { name: "🔈 Voice replies off" }).click();
  await expect(page.getByRole("button", { name: "🔊 Voice replies on" })).toHaveAttribute("aria-pressed", "true");

  await page.getByRole("button", { name: "Speak" }).click();
  await expect(page.getByRole("button", { name: "Stop listening" })).toBeVisible();
  await say(page, "something spicy", false);
  await expect(page.getByLabel("Message")).toHaveValue("something spicy");
  await say(page, "something spicy under 300");
  await expect(page.getByLabel("Message")).toHaveValue("something spicy under 300");
  await expect(page.getByRole("button", { name: "Speak" })).toBeVisible(); // recognition ended
  expect(s.chats || []).toHaveLength(0); // speech alone never sends

  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByText("Here's your order from Urban Junction 109.")).toBeVisible();
  expect(s.chats).toEqual(["something spicy under 300"]);
  expect(await spoken(page)).toEqual([{ text: "Here's your order from Urban Junction 109.", lang: "en-IN" }]);
  expect(s.confirms).toHaveLength(0);
});

test("voice: a spoken yes goes through the normal chat approval step, not straight to confirm", async ({ page }) => {
  const s: State = { cart: emptyCart, orders: [], confirms: [] };
  const placedReply = { conversation_id: "c1", kind: "placed", text: "Order placed! Order abcd1234.", cart: emptyCart,
    preview: null, order, trace: [], latency_ms: 80 };
  await mockApi(page, s, (msg) => {
    if (msg === "haan, order kar do") { s.orders = [order]; return placedReply; }
    return previewReply;
  });
  await fakeSpeech(page);
  await startAsTestUser(page);
  await page.getByLabel("Message").fill("something spicy under 300");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByRole("button", { name: "Confirm order" })).toBeEnabled();

  await page.getByRole("button", { name: "Speak" }).click();
  await say(page, "haan, order kar do");
  await expect(page.getByLabel("Message")).toHaveValue("haan, order kar do");
  expect(s.chats).toEqual(["something spicy under 300"]); // waiting for Send
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByText("Order placed! Order abcd1234.")).toBeVisible();
  expect(s.chats).toEqual(["something spicy under 300", "haan, order kar do"]);
  expect(s.confirms).toHaveLength(0); // the server's approval parser decided, via /api/genie/chat/stream
  await expect(page.getByTestId("order")).toContainText("PLACED");
});

test("voice controls are hidden when the browser has no Web Speech API", async ({ page }) => {
  const s: State = { cart: emptyCart, orders: [], confirms: [] };
  await mockApi(page, s, () => previewReply);
  await page.addInitScript(() => {
    const w = window as unknown as Record<string, unknown>;
    delete w.SpeechRecognition;
    delete w.webkitSpeechRecognition;
    delete w.speechSynthesis;
    delete (Window.prototype as unknown as Record<string, unknown>).speechSynthesis;
  });
  await startAsTestUser(page);
  await expect(page.getByLabel("Message")).toBeVisible();
  await expect(page.getByRole("button", { name: "Speak" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: /Voice replies/ })).toHaveCount(0);
});

// Group carts: the server owns the rules; the panel shows the shared cart and only offers adds from the
// combined-restrictions menu. Later-registered routes take precedence over mockApi's.
const member = (over: object = {}) => ({
  invite_code: "ABCD2345", status: "open", role: "member", max_members: 10, can_checkout: false, order: null,
  members: [
    { name: "Asha", role: "owner", diet: "nonveg", allergens: [], is_you: false },
    { name: "group member 1", role: "member", diet: "veg", allergens: ["peanut"], is_you: true },
  ],
  restrictions: { veg_types_allowed: ["veg"], jain_only: false, allergens_excluded: ["peanut"] },
  cart: { ...cartV1, items: [], total_inr: 0 }, ...over });

test("group member joins with a code, adds from the group menu, and can't check out", async ({ page }) => {
  const s: State = { cart: emptyCart, orders: [], confirms: [] };
  await mockApi(page, s, () => previewReply);
  let groups: unknown[] = [];
  const posted: unknown[] = [];
  await page.route(`${API}/api/groups**`, async (route) => {
    const url = new URL(route.request().url());
    const method = route.request().method();
    const json = (body: unknown, status = 200) =>
      route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
    if (url.pathname === "/api/groups" && method === "GET") return json({ ok: true, groups });
    if (url.pathname === "/api/groups/join") {
      expect(route.request().postDataJSON()).toEqual({ invite_code: "abcd-2345" });
      groups = [member()];
      return json({ ok: true, group: groups[0] });
    }
    if (url.pathname === "/api/groups/ABCD2345/menu") {
      return json({ ok: true, menu: { restaurant: { restaurant_id: "R109", name: "Urban Junction 109" },
        items: [{ dish_id: "D2724", name: "Pav Bhaji (Regular)", price_inr: 92, veg_type: "veg", allergens: [] },
                { dish_id: "D2725", name: "Lemon Rice", price_inr: 120, veg_type: "veg", allergens: [] }] } });
    }
    if (url.pathname === "/api/groups/ABCD2345/items" && method === "POST") {
      const body = route.request().postDataJSON();
      posted.push(body);
      if (body.dish_id === "D2725") {
        return json({ ok: false, error_code: "ALLERGEN_CONFLICT",
          message: "Lemon Rice (D2725) contains peanut, which is in group member 2's allergy list.", details: {} }, 409);
      }
      groups = [member({ cart: { ...cartV1, total_inr: 92 } })];
      return json({ ok: true, group: groups[0] });
    }
    return json({ ok: false, error_code: "NOT_MOCKED", message: url.pathname }, 404);
  });
  await startAsTestUser(page);
  const panel = page.getByTestId("group-panel");
  await panel.getByLabel("Invite code").fill("abcd-2345");
  await panel.getByRole("button", { name: "Join" }).click();
  await expect(panel.getByTestId("invite-code")).toHaveText("ABCD2345");
  await expect(panel.getByText("group member 1 (you): veg, no peanut")).toBeVisible();
  await expect(panel.getByText("Every item must suit everyone: veg · no peanut")).toBeVisible();
  await expect(panel.getByText("Only the owner can place this order.")).toBeVisible();

  await panel.getByRole("button", { name: "Add from the menu" }).click();
  await panel.getByRole("button", { name: "Add Pav Bhaji (Regular)" }).click();
  await expect(panel.getByText("1 × Pav Bhaji (Regular)")).toBeVisible();
  await panel.getByRole("button", { name: "Add Lemon Rice" }).click();
  await expect(panel.getByRole("alert")).toContainText("group member 2's allergy list");
  expect(posted).toEqual([{ dish_id: "D2724", quantity: 1 }, { dish_id: "D2725", quantity: 1 }]);
  // The member's own cart panel is untouched: the group cart belongs to the owner.
  await expect(page.locator("aside > div").first()).toContainText("Empty");
});

test("group owner starts a group, shares the code, and sees members' items in the cart", async ({ page }) => {
  const s: State = { cart: emptyCart, orders: [], confirms: [] };
  await mockApi(page, s, () => previewReply);
  let groups: unknown[] = [];
  let polls = 0;
  const ownerGroup = (cart: object) => member({ role: "owner", can_checkout: true, cart,
    members: [{ name: "the group owner", role: "owner", diet: "veg", allergens: ["peanut"], is_you: true },
              { name: "Ravi", role: "member", diet: "jain", allergens: [], is_you: false }] });
  await page.route(`${API}/api/groups**`, async (route) => {
    const url = new URL(route.request().url());
    const json = (body: unknown, status = 200) =>
      route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
    if (url.pathname === "/api/groups" && route.request().method() === "POST") {
      groups = [ownerGroup({ ...emptyCart, group: { invite_code: "ABCD2345", member_count: 1 } })];
      return json({ ok: true, group: groups[0] }, 201);
    }
    if (url.pathname === "/api/groups") {
      // A member adds an item between polls; the owner's cart panel follows the group cart.
      if (groups.length && ++polls > 1) {
        groups = [ownerGroup({ ...cartV1, version: 7, group: { invite_code: "ABCD2345", member_count: 2 } })];
      }
      return json({ ok: true, groups });
    }
    return json({ ok: false, error_code: "NOT_MOCKED", message: url.pathname }, 404);
  });
  await startAsTestUser(page);
  const panel = page.getByTestId("group-panel");
  await panel.getByRole("button", { name: "Start a group order" }).click();
  await expect(panel.getByTestId("invite-code")).toHaveText("ABCD2345");
  await expect(panel.getByText("ask Genie to place the order")).toBeVisible();
  await expect(panel.getByRole("button", { name: "Start a group order" })).toHaveCount(0);
  await expect(page.locator("aside").getByText("Group order (2 people)")).toBeVisible({ timeout: 12_000 });
  await expect(page.locator("aside > div").first()).toContainText("Pav Bhaji (Regular)");
});
