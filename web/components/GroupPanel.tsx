"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, api, inr, type Cart, type Group, type GroupMenu } from "@/lib/api";

const POLL_MS = 5000;

/** Group orders: the owner shares an invite code; members add to the owner's cart. The server checks every item
 * against every member's diet and allergens. Only the owner checks out, through Genie's normal confirmation. */
export function GroupPanel({ onOwnerCart, onAuthError }: {
  onOwnerCart: (c: Cart) => void; onAuthError: (e: unknown) => void;
}) {
  const [groups, setGroups] = useState<Group[]>([]);
  const [closed, setClosed] = useState<Group[]>([]);
  const [code, setCode] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const fail = useCallback((e: unknown) => {
    if (e instanceof ApiError && e.status === 401) { onAuthError(e); return; }
    setErr(e instanceof Error ? e.message : String(e));
  }, [onAuthError]);

  // Keeps the list fresh; a group that disappears (ordered or disbanded) is fetched once to show how it ended.
  const known = useRef<Group[]>([]);
  const refresh = useCallback(async () => {
    const now = (await api<{ groups: Group[] }>("/api/groups")).groups;
    const gone = known.current.filter((g) => !now.some((n) => n.invite_code === g.invite_code));
    known.current = now;
    const ended = await Promise.all(gone.map((g) =>
      api<{ group: Group }>(`/api/groups/${g.invite_code}`).then((r) => r.group).catch(() => null)));
    setGroups(now);
    const done = ended.filter((g): g is Group => g !== null);
    if (done.length) setClosed((xs) => [...xs, ...done]);
    for (const g of now) if (g.role === "owner" && g.cart) onOwnerCart(g.cart);
  }, [onOwnerCart]);

  const openCodes = groups.map((g) => g.invite_code).join(",");
  useEffect(() => {
    let stop = false;
    (async () => {
      do {
        try { await refresh(); } catch (e) { fail(e); return; }
        if (!known.current.length) return; // nothing to watch until the user starts or joins a group
        await new Promise((r) => setTimeout(r, POLL_MS));
      } while (!stop);
    })();
    return () => { stop = true; };
  }, [openCodes, refresh, fail]);

  async function act(fn: () => Promise<unknown>) {
    setBusy(true);
    setErr(null);
    try { await fn(); await refresh(); } catch (e) { fail(e); } finally { setBusy(false); }
  }

  const start = () => act(() => api("/api/groups", { method: "POST" }));
  const join = () => act(async () => {
    await api("/api/groups/join", { method: "POST", json: { invite_code: code } });
    setCode("");
  });

  return (
    <div className="rounded-2xl bg-white p-4 shadow" data-testid="group-panel">
      <h2 className="mb-2 font-semibold">Group order</h2>
      {groups.map((g) => <GroupCard key={g.invite_code} g={g} busy={busy} act={act} onError={fail} />)}
      {closed.map((g) => (
        <p key={g.invite_code} className="mb-2 rounded bg-gray-50 p-2 text-sm text-gray-600">
          Group {g.invite_code}: {g.status === "ordered" && g.order
            ? `the owner placed the order (${inr(g.order.total_inr)}).` : "the owner ended this group order."}
          <button className="ml-2 underline" onClick={() => setClosed((xs) => xs.filter((x) => x !== g))}>Dismiss</button>
        </p>
      ))}
      {!groups.some((g) => g.role === "owner") && (
        <button disabled={busy} onClick={start} className="mb-2 rounded-lg border px-3 py-1 text-sm disabled:opacity-50">
          Start a group order</button>
      )}
      <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); if (code.trim()) join(); }}>
        <input className="input flex-1" placeholder="Invite code" value={code} aria-label="Invite code"
          onChange={(e) => setCode(e.target.value)} />
        <button disabled={busy || !code.trim()} className="rounded-lg border px-3 text-sm disabled:opacity-50">Join</button>
      </form>
      {err && <p role="alert" className="mt-2 text-xs text-red-700">{err}</p>}
    </div>
  );
}

function GroupCard({ g, busy, act, onError }: {
  g: Group; busy: boolean; act: (fn: () => Promise<unknown>) => void; onError: (e: unknown) => void;
}) {
  const [menu, setMenu] = useState<GroupMenu | null>(null);
  const base = `/api/groups/${g.invite_code}`;
  const r = g.restrictions;
  const rules = [r.jain_only ? "jain" : r.veg_types_allowed.join("/"),
    r.allergens_excluded.length ? `no ${r.allergens_excluded.join(", ")}` : ""].filter(Boolean).join(" · ");

  async function showMenu() {
    try { setMenu((await api<{ menu: GroupMenu }>(`${base}/menu`)).menu); } catch (e) { onError(e); }
  }

  return (
    <div className="mb-3 space-y-2 text-sm" data-testid="group">
      <div className="flex items-center justify-between">
        <span>{g.role === "owner" ? "Share code " : "Joined "}
          <span className="rounded bg-orange-100 px-1.5 font-mono font-semibold" data-testid="invite-code">{g.invite_code}</span></span>
        {g.role === "owner"
          ? <button disabled={busy} onClick={() => act(() => api(base, { method: "DELETE" }))} className="text-xs underline">End group</button>
          : <button disabled={busy} onClick={() => act(() => api(`${base}/leave`, { method: "POST" }))} className="text-xs underline">Leave</button>}
      </div>
      <ul className="text-xs text-gray-600">
        {g.members.map((m, i) => (
          <li key={i}>{m.role === "owner" ? "👑 " : "• "}{m.name}{m.is_you ? " (you)" : ""}: {m.diet}
            {m.allergens.length ? `, no ${m.allergens.join(", ")}` : ""}</li>
        ))}
      </ul>
      <p className="text-xs text-gray-500">Every item must suit everyone: {rules}</p>
      {g.cart && g.cart.items.length > 0 ? (
        <ul className="space-y-1">
          {g.cart.items.map((i) => (
            <li key={i.dish_id} className="flex items-center justify-between gap-2">
              <span>{i.quantity} × {i.name}</span>
              <span className="flex items-center gap-1">
                <button aria-label={`One less ${i.name}`} disabled={busy} className="rounded border px-1.5"
                  onClick={() => act(() => api(`${base}/items/${i.dish_id}`, { method: "PATCH", json: { quantity: i.quantity - 1 } }))}>−</button>
                <button aria-label={`One more ${i.name}`} disabled={busy} className="rounded border px-1.5"
                  onClick={() => act(() => api(`${base}/items/${i.dish_id}`, { method: "PATCH", json: { quantity: i.quantity + 1 } }))}>+</button>
                {inr(i.line_total_inr)}
              </span>
            </li>
          ))}
          <li className="flex justify-between border-t pt-1 font-semibold"><span>Total</span><span>{inr(g.cart.total_inr)}</span></li>
        </ul>
      ) : <p className="text-xs text-gray-500">The group cart is empty.</p>}
      {g.cart?.warnings.map((w, i) => <p key={i} className="text-xs text-amber-700">{w.message}</p>)}
      <p className="text-xs text-gray-500">{g.can_checkout
        ? "When everyone has added their food, ask Genie to place the order. You confirm it as usual."
        : "Only the owner can place this order."}</p>
      <button onClick={showMenu} className="text-xs underline">{menu ? "Refresh menu" : "Add from the menu"}</button>
      {menu && (menu.restaurant ? (
        <ul className="max-h-48 space-y-1 overflow-y-auto rounded border p-2" data-testid="group-menu">
          <li className="text-xs text-gray-500">{menu.restaurant.name}: dishes everyone in the group can eat</li>
          {menu.items.map((d) => (
            <li key={d.dish_id} className="flex items-center justify-between gap-2">
              <span>{d.name} <span className="text-xs text-gray-400">{inr(d.price_inr)}</span></span>
              <button disabled={busy} className="rounded border px-2 text-xs" aria-label={`Add ${d.name}`}
                onClick={() => act(() => api(`${base}/items`, { method: "POST", json: { dish_id: d.dish_id, quantity: 1 } }))}>
                Add</button>
            </li>
          ))}
        </ul>
      ) : <p className="text-xs text-gray-500">{menu.message}</p>)}
    </div>
  );
}
