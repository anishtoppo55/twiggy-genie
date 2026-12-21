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

type State = { cart: unknown; orders: unknown[]; confirms: unknown[] };

async function mockApi(page: Page, s: State, chat: (msg: string) => unknown) {
  const json = (route: Route, body: unknown, status = 200) =>
    route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
  await page.route(`${API}/api/**`, async (route) => {
    const url = new URL(route.request().url());
    const method = route.request().method();
    if (url.pathname === "/api/eval/token") return json(route, { token: "test-token" });
    if (url.pathname === "/api/profile") return json(route, profile);
    if (url.pathname === "/api/cart") return json(route, { ok: true, cart: s.cart });
    if (url.pathname === "/api/orders" && method === "GET") return json(route, { ok: true, orders: s.orders });
    if (url.pathname === "/api/genie/chat") {
      const { message } = route.request().postDataJSON();
      return json(route, { ok: true, ...(chat(message) as object) });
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
