"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import {
  ALLERGENS, CITIES, DIETS, ApiError, api, inr, streamChat, tokenStore, watchOrder,
  type Cart, type GenieReply, type Order, type Preview, type Profile, type StreamEvent, type TraceEntry,
} from "@/lib/api";
import { GroupPanel } from "./GroupPanel";
import { canListen, canSpeak, listen, micErrorMessage, speak, speakPref, stopSpeaking, type Recognition } from "@/lib/voice";

type LiveStep = { index: number; tool: string; args: Record<string, unknown>; by: string; done?: boolean;
  ok?: boolean; error_code?: string | null; ms?: number; summary?: string };
type Live = { steps: LiveStep[]; text: string };

type Msg = { id: number; role: "user" | "genie"; text: string; kind?: GenieReply["kind"]; trace?: TraceEntry[];
  preview?: Preview | null; latency?: number };

const ACTIVE = new Set(["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY"]);
const SUGGESTIONS = ["Something spicy under ₹300 that arrives in 30 minutes",
  "A light lunch", "Where is my order?"];

export function GenieApp({ onLogout }: { onLogout: () => void }) {
  const [profile, setProfile] = useState<Profile | null>(null);
  const [cart, setCart] = useState<Cart | null>(null);
  const [orders, setOrders] = useState<Order[]>([]);
  const [msgs, setMsgs] = useState<Msg[]>([]);
  const [conv, setConv] = useState<string | null>(null);
  const [pending, setPending] = useState<Preview | null>(null);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [live, setLive] = useState<Live | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [showProfile, setShowProfile] = useState(false);
  // GenieApp only renders in the browser (Root waits for the client-side token), so feature checks are safe here.
  const [micOk] = useState(canListen);
  const [ttsOk] = useState(canSpeak);
  const [speakOn, setSpeakOn] = useState(speakPref.get);
  const [listening, setListening] = useState(false);
  const rec = useRef<Recognition | null>(null);
  const nextId = useRef(1);
  const bottom = useRef<HTMLDivElement>(null);

  const handleErr = useCallback((e: unknown) => {
    if (e instanceof ApiError && e.status === 401) { tokenStore.clear(); onLogout(); return; }
    setError(e instanceof Error ? e.message : String(e));
  }, [onLogout]);

  const refreshOrders = useCallback(async () => {
    try { setOrders((await api<{ orders: Order[] }>("/api/orders")).orders); } catch (e) { handleErr(e); }
  }, [handleErr]);

  useEffect(() => {
    (async () => {
      try {
        setProfile(await api<Profile>("/api/profile"));
        setCart((await api<{ cart: Cart }>("/api/cart")).cart);
        await refreshOrders();
      } catch (e) { handleErr(e); }
    })();
  }, [handleErr, refreshOrders]);

  // Pushed tracking: one SSE stream per active order; the server pushes each status change as it happens.
  // A dropped connection reconnects after a short pause (the reconnect starts with a fresh snapshot).
  const activeIds = orders.filter((o) => ACTIVE.has(o.status)).map((o) => o.order_id).join(",");
  useEffect(() => {
    if (!activeIds) return;
    const ctl = new AbortController();
    const update = (o: Order) => setOrders((xs) => xs.map((x) => (x.order_id === o.order_id ? o : x)));
    for (const id of activeIds.split(",")) {
      (async () => {
        while (!ctl.signal.aborted) {
          let last: Order | null = null;
          try {
            await watchOrder(id, (o) => { last = o; update(o); }, ctl.signal);
          } catch (e) {
            if (ctl.signal.aborted) return;
            if (e instanceof ApiError && (e.status === 401 || e.status === 404)) { handleErr(e); return; }
          }
          if (last && !ACTIVE.has((last as Order).status)) return;
          await new Promise((r) => setTimeout(r, 3000));
        }
      })();
    }
    return () => ctl.abort();
  }, [activeIds, handleErr]);

  useEffect(() => () => { rec.current?.abort(); stopSpeaking(); }, []);

  useEffect(() => { bottom.current?.scrollIntoView({ behavior: "smooth" }); }, [msgs, busy, live]);

  function push(m: Omit<Msg, "id">) {
    setMsgs((xs) => [...xs, { ...m, id: nextId.current++ }]);
  }

  function apply(r: GenieReply) {
    setConv(r.conversation_id);
    if (r.cart) setCart(r.cart);
    const isPreview = r.kind === "preview" || r.kind === "high_value_confirm";
    setPending(isPreview ? r.preview : null);
    push({ role: "genie", text: r.text, kind: r.kind, trace: r.trace, preview: isPreview ? r.preview : null,
           latency: r.latency_ms });
    if (speakOn) speak(r.text);
    if (r.kind === "placed") refreshOrders();
  }

  // Speech-to-text only fills the message box; the customer reviews it and presses Send, so a spoken "yes"
  // reaches the same server-side approval step as a typed one.
  function toggleMic() {
    if (listening) { rec.current?.stop(); return; }
    stopSpeaking(); // don't transcribe Genie's own voice
    setError(null);
    const base = input.trim();
    rec.current = listen(
      (t) => setInput(base ? `${base} ${t}` : t),
      (err) => { const m = micErrorMessage(err); if (m) setError(m); },
      () => { setListening(false); rec.current = null; },
    );
    setListening(!!rec.current);
  }

  function toggleSpeak() {
    const on = !speakOn;
    setSpeakOn(on);
    speakPref.set(on);
    if (!on) stopSpeaking();
  }

  async function send(text: string) {
    const msg = text.trim();
    if (!msg || busy) return;
    rec.current?.abort();
    stopSpeaking();
    setInput("");
    setError(null);
    push({ role: "user", text: msg });
    setPending(null); // anything typed withdraws the on-screen approval; the server decides what "yes" means
    setBusy(true);
    setLive({ steps: [], text: "" });
    try {
      apply(await streamChat({ message: msg, conversation_id: conv }, onStreamEvent));
    } catch (e) { handleErr(e); } finally { setBusy(false); setLive(null); }
  }

  // Live trace: tool calls appear as they start and are ticked off as they finish; then the reply streams in.
  function onStreamEvent(e: StreamEvent) {
    setLive((l) => {
      if (!l) return l;
      if (e.event === "tool_start") return { ...l, steps: [...l.steps, { ...e.data }] };
      if (e.event === "tool_end") {
        return { ...l, steps: l.steps.map((s) => (s.index === e.data.index ? { ...s, ...e.data, done: true } : s)) };
      }
      if (e.event === "token") return { ...l, text: l.text + e.data.text };
      return l;
    });
  }

  async function confirm(p: Preview) {
    if (!conv || busy) return;
    setBusy(true);
    setError(null);
    push({ role: "user", text: p.stage === "high_value" ? "✔ Confirm again (above ₹2,000)" : "✔ Confirm order" });
    try {
      apply(await api<GenieReply>("/api/genie/confirm", { method: "POST",
        json: { conversation_id: conv, preview_id: p.preview_id } }));
    } catch (e) { handleErr(e); } finally { setBusy(false); }
  }

  async function cancelOrder(id: string) {
    try {
      await api(`/api/orders/${id}/cancel`, { method: "POST" });
      await refreshOrders();
    } catch (e) { handleErr(e); }
  }

  return (
    <div className="flex h-screen flex-col bg-orange-50">
      <header className="flex items-center justify-between border-b bg-white px-4 py-2">
        <div className="font-bold text-orange-600">Twiggy Genie</div>
        {profile && (
          <div className="flex items-center gap-3 text-sm text-gray-600">
            <span>{profile.city} · {profile.diet}{profile.allergens.length ? ` · no ${profile.allergens.join(", ")}` : ""}
              {profile.default_budget_inr ? ` · usual ${inr(profile.default_budget_inr)}` : ""}</span>
            {ttsOk && (
              <button className="underline" onClick={toggleSpeak} aria-pressed={speakOn}>
                {speakOn ? "🔊 Voice replies on" : "🔈 Voice replies off"}</button>
            )}
            <button className="underline" onClick={() => setShowProfile(true)}>Profile</button>
            <button className="underline" onClick={() => { tokenStore.clear(); onLogout(); }}>Log out</button>
          </div>
        )}
      </header>

      <div className="flex min-h-0 flex-1 flex-col gap-3 p-3 lg:flex-row">
        <section className="flex min-h-0 flex-1 flex-col rounded-2xl bg-white shadow">
          <div className="flex-1 space-y-3 overflow-y-auto p-4" aria-live="polite">
            {msgs.length === 0 && (
              <div className="text-sm text-gray-500">
                <p className="mb-2">Tell Genie what you feel like eating. Try:</p>
                <div className="flex flex-wrap gap-2">
                  {SUGGESTIONS.map((s) => (
                    <button key={s} onClick={() => send(s)} className="rounded-full border px-3 py-1 hover:bg-orange-50">{s}</button>
                  ))}
                </div>
              </div>
            )}
            {msgs.map((m) => (
              <MessageBubble key={m.id} m={m} cart={cart} pending={pending} busy={busy}
                onConfirm={confirm} onDecline={() => send("no")} />
            ))}
            {busy && live ? <LiveTrace live={live} /> : busy && <div className="text-sm text-gray-400">Genie is working…</div>}
            <div ref={bottom} />
          </div>
          {error && <p role="alert" className="mx-4 mb-2 rounded bg-red-50 p-2 text-sm text-red-700">{error}</p>}
          <form className="flex gap-2 border-t p-3" onSubmit={(e) => { e.preventDefault(); send(input); }}>
            <input className="input flex-1" placeholder="e.g. paneer biryani for two under ₹700" value={input}
              onChange={(e) => setInput(e.target.value)} disabled={busy} aria-label="Message" />
            {micOk && (
              <button type="button" onClick={toggleMic} disabled={busy} aria-pressed={listening}
                aria-label={listening ? "Stop listening" : "Speak"} title={listening ? "Stop listening" : "Speak your message"}
                className={`rounded-lg border px-3 disabled:opacity-50 ${listening ? "animate-pulse border-red-400 bg-red-50 text-red-700" : ""}`}>
                {listening ? "● Listening" : "🎤"}
              </button>
            )}
            <button className="rounded-lg bg-orange-600 px-4 text-white disabled:opacity-50" disabled={busy || !input.trim()}>
              Send
            </button>
          </form>
        </section>

        <aside className="flex w-full flex-col gap-3 overflow-y-auto lg:w-96">
          <CartPanel cart={cart} />
          <GroupPanel onOwnerCart={setCart} onAuthError={handleErr} />
          <OrdersPanel orders={orders} onCancel={cancelOrder} />
        </aside>
      </div>

      {showProfile && profile && (
        <ProfileDialog profile={profile} onClose={() => setShowProfile(false)}
          onSaved={(p) => { setProfile(p); setShowProfile(false); api<{ cart: Cart }>("/api/cart").then((r) => setCart(r.cart)); }} />
      )}
    </div>
  );
}

function MessageBubble({ m, cart, pending, busy, onConfirm, onDecline }: {
  m: Msg; cart: Cart | null; pending: Preview | null; busy: boolean;
  onConfirm: (p: Preview) => void; onDecline: () => void;
}) {
  const mine = m.role === "user";
  const tools = (m.trace || []).filter((t) => t.by !== "system");
  const isCurrent = !!m.preview && pending?.preview_id === m.preview.preview_id && pending.stage === m.preview.stage;
  // Confirmation is only offered for the latest preview, and only while the cart is exactly what was previewed.
  const stale = m.preview?.cart_version != null && cart != null && cart.version !== m.preview.cart_version;
  return (
    <div className={`flex ${mine ? "justify-end" : "justify-start"}`}>
      <div className={`max-w-[85%] rounded-2xl px-4 py-2 text-sm ${mine ? "bg-orange-600 text-white" : "bg-gray-100"}`}>
        <p className="whitespace-pre-wrap">{m.text}</p>
        {m.preview && m.kind === "preview" && <PreviewCard p={m.preview} />}
        {m.preview && (m.kind === "preview" || m.kind === "high_value_confirm") && (
          <div className="mt-2 flex flex-wrap gap-2">
            <button disabled={!isCurrent || stale || busy} onClick={() => onConfirm(m.preview!)}
              className="rounded-lg bg-green-600 px-3 py-1 text-white disabled:opacity-40">
              {m.kind === "high_value_confirm" ? `Yes, place ${inr(m.preview.total_inr)} order` : "Confirm order"}
            </button>
            <button disabled={!isCurrent || busy} onClick={onDecline}
              className="rounded-lg border border-gray-300 px-3 py-1 disabled:opacity-40">Not now</button>
            {!isCurrent && <span className="self-center text-xs text-gray-500">This preview is no longer active.</span>}
            {isCurrent && stale && <span className="self-center text-xs text-red-600">Cart changed; ask Genie for a new preview.</span>}
          </div>
        )}
        {tools.length > 0 && (
          <details className="mt-2 text-xs text-gray-500">
            <summary className="cursor-pointer">{tools.length} tool call{tools.length > 1 ? "s" : ""}{m.latency ? ` · ${(m.latency / 1000).toFixed(1)} s` : ""}</summary>
            <ul className="mt-1 space-y-0.5 font-mono">
              {tools.map((t, i) => (
                <li key={i} className={t.ok ? "" : "text-red-600"}>
                  {t.ok ? "✓" : "✗"} {t.tool}({Object.entries(t.args).map(([k, v]) => `${k}=${JSON.stringify(v)}`).join(", ")})
                  {t.error_code ? ` → ${t.error_code}` : ""} <span className="text-gray-400">{t.ms}ms</span>
                </li>
              ))}
            </ul>
          </details>
        )}
      </div>
    </div>
  );
}

function LiveTrace({ live }: { live: Live }) {
  const steps = live.steps.filter((s) => s.by !== "system");
  return (
    <div className="flex justify-start" data-testid="live-trace">
      <div className="max-w-[85%] rounded-2xl bg-gray-100 px-4 py-2 text-sm">
        {live.text ? <p className="whitespace-pre-wrap">{live.text}</p> : <p className="text-gray-400">Genie is working…</p>}
        {steps.length > 0 && (
          <ul className="mt-2 space-y-0.5 font-mono text-xs text-gray-500">
            {steps.map((s) => (
              <li key={s.index} className={s.done && !s.ok ? "text-red-600" : ""}>
                {!s.done ? "…" : s.ok ? "✓" : "✗"} {s.tool}
                {s.done ? ` → ${s.summary}` : ""}{s.done ? <span className="text-gray-400"> {s.ms}ms</span> : null}
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}

function PreviewCard({ p }: { p: Preview }) {
  return (
    <div className="mt-2 rounded-xl border border-orange-200 bg-white p-3 text-gray-800">
      <div className="mb-1 font-medium">{p.restaurant?.name}</div>
      <ul className="space-y-0.5">
        {p.items?.map((i) => (
          <li key={i.dish_id} className="flex justify-between gap-4">
            <span>{i.quantity} × {i.name}</span><span>{inr(i.line_total_inr)}</span>
          </li>
        ))}
      </ul>
      <div className="mt-2 flex justify-between border-t pt-1 font-semibold">
        <span>Total · ETA {p.eta_minutes} min</span><span>{inr(p.total_inr)}</span>
      </div>
      {p.requires_high_value_approval && (
        <p className="mt-1 text-xs text-amber-700">Above ₹2,000: you will be asked to confirm twice.</p>
      )}
      {p.warnings?.map((w) => <p key={w.code} className="mt-1 text-xs text-amber-700">{w.message}</p>)}
    </div>
  );
}

function CartPanel({ cart }: { cart: Cart | null }) {
  return (
    <div className="rounded-2xl bg-white p-4 shadow">
      <h2 className="mb-2 font-semibold">Cart</h2>
      {cart?.group && (
        <p className="mb-1 text-xs text-orange-700">Group order ({cart.group.member_count} people): every item is checked against everyone&apos;s diet and allergies.</p>
      )}
      {!cart || cart.items.length === 0 ? (
        <p className="text-sm text-gray-500">Empty</p>
      ) : (
        <>
          <p className="text-xs text-gray-500">{cart.restaurant?.name}{cart.restaurant && !cart.restaurant.is_open_now ? " (closed)" : ""}</p>
          <ul className="my-2 space-y-1 text-sm">
            {cart.items.map((i) => (
              <li key={i.dish_id} className="flex justify-between gap-2">
                <span>{i.quantity} × {i.name} <span className="text-xs text-gray-400">{i.dish_id}</span></span>
                <span>{inr(i.line_total_inr)}</span>
              </li>
            ))}
          </ul>
          <div className="flex justify-between border-t pt-1 text-sm font-semibold">
            <span>Total{cart.eta_minutes ? ` · ETA ${cart.eta_minutes} min` : ""}</span><span>{inr(cart.total_inr)}</span>
          </div>
          {cart.max_total_inr && <p className="mt-1 text-xs text-gray-500">Your limit: {inr(cart.max_total_inr)}</p>}
          {cart.warnings.map((w, i) => <p key={i} className="mt-1 text-xs text-amber-700">{w.message}</p>)}
        </>
      )}
    </div>
  );
}

function OrdersPanel({ orders, onCancel }: { orders: Order[]; onCancel: (id: string) => void }) {
  return (
    <div className="rounded-2xl bg-white p-4 shadow">
      <h2 className="mb-2 font-semibold">Orders</h2>
      {orders.length === 0 && <p className="text-sm text-gray-500">No orders yet</p>}
      <ul className="space-y-3">
        {orders.map((o) => (
          <li key={o.order_id} className="text-sm" data-testid="order">
            <div className="flex justify-between">
              <span className="font-medium">{o.restaurant.name}</span>
              <span className={`rounded px-1.5 text-xs ${o.status === "CANCELLED" ? "bg-gray-200" :
                o.status === "DELIVERED" ? "bg-green-100 text-green-800" : "bg-orange-100 text-orange-800"}`}>
                {o.status.replaceAll("_", " ")}</span>
            </div>
            <div className="text-xs text-gray-500">{o.order_id.slice(0, 8)} · {inr(o.total_inr)} · ETA {o.eta_minutes} min</div>
            <ol className="mt-1 flex flex-wrap gap-1 text-[11px] text-gray-500">
              {o.timeline.map((e) => (
                <li key={e.status}>{e.status.replaceAll("_", " ")} {new Date(e.at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })} ›</li>
              ))}
            </ol>
            {o.cancelable && (
              <button onClick={() => onCancel(o.order_id)} className="mt-1 text-xs text-red-600 underline">Cancel order</button>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}

function ProfileDialog({ profile, onClose, onSaved }: { profile: Profile; onClose: () => void; onSaved: (p: Profile) => void }) {
  const [city, setCity] = useState(profile.city);
  const [diet, setDiet] = useState(profile.diet);
  const [allergens, setAllergens] = useState(profile.allergens);
  const [budget, setBudget] = useState(profile.default_budget_inr ? String(profile.default_budget_inr) : "");
  const [address, setAddress] = useState(profile.address || "");
  const [err, setErr] = useState<string | null>(null);

  async function save() {
    try {
      const body: Record<string, unknown> = { city, diet, allergens, address: address || null };
      if (budget) body.default_budget_inr = Number(budget);
      onSaved(await api<Profile>("/api/profile", { method: "PATCH", json: body }));
    } catch (e) { setErr(e instanceof Error ? e.message : String(e)); }
  }

  return (
    <div className="fixed inset-0 flex items-center justify-center bg-black/30 p-4" role="dialog" aria-modal>
      <div className="w-full max-w-md space-y-3 rounded-2xl bg-white p-5 shadow-xl">
        <h2 className="font-semibold">Profile</h2>
        <div className="grid grid-cols-2 gap-2">
          <select className="input" value={city} onChange={(e) => setCity(e.target.value)}>
            {CITIES.map((c) => <option key={c}>{c}</option>)}
          </select>
          <select className="input" value={diet} onChange={(e) => setDiet(e.target.value as Profile["diet"])}>
            {DIETS.map((d) => <option key={d}>{d}</option>)}
          </select>
        </div>
        <div className="flex flex-wrap gap-2">
          {ALLERGENS.map((a) => (
            <button key={a} type="button" onClick={() => setAllergens((xs) => xs.includes(a) ? xs.filter((x) => x !== a) : [...xs, a])}
              className={`rounded-full border px-2 py-0.5 text-sm ${allergens.includes(a) ? "border-red-400 bg-red-50 text-red-700" : ""}`}>
              {a.replace("_", " ")}
            </button>
          ))}
        </div>
        <input className="input" placeholder="Delivery address" value={address} onChange={(e) => setAddress(e.target.value)} />
        <input className="input" type="number" min={1} placeholder="Usual budget ₹" value={budget} onChange={(e) => setBudget(e.target.value)} />
        {err && <p className="text-sm text-red-600">{err}</p>}
        <div className="flex justify-end gap-2">
          <button onClick={onClose} className="rounded-lg border px-3 py-1">Cancel</button>
          <button onClick={save} className="rounded-lg bg-orange-600 px-3 py-1 text-white">Save</button>
        </div>
      </div>
    </div>
  );
}
