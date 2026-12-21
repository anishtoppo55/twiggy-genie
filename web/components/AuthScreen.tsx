"use client";

import { useState } from "react";
import { ALLERGENS, CITIES, DIETS, api, tokenStore, type Diet } from "@/lib/api";

export function AuthScreen({ onAuthed }: { onAuthed: () => void }) {
  const [mode, setMode] = useState<"login" | "signup" | "eval">("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [name, setName] = useState("");
  const [city, setCity] = useState<string>("Bengaluru");
  const [diet, setDiet] = useState<Diet>("veg");
  const [allergens, setAllergens] = useState<string[]>([]);
  const [budget, setBudget] = useState("");
  const [address, setAddress] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      const budgetNum = budget ? Number(budget) : undefined;
      let res: { token: string };
      if (mode === "login") {
        res = await api("/api/auth/login", { method: "POST", json: { email, password } });
      } else if (mode === "signup") {
        res = await api("/api/auth/signup", {
          method: "POST",
          json: { email, password, name: name || undefined, city, diet, allergens, address: address || undefined,
                  default_budget_inr: budgetNum },
        });
      } else {
        res = await api("/api/eval/token", { method: "POST", json: { city, diet, allergens, budget: budgetNum } });
      }
      tokenStore.set(res.token);
      onAuthed();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  const needsProfile = mode !== "login";
  return (
    <main className="flex min-h-screen items-center justify-center bg-orange-50 p-4">
      <form onSubmit={submit} className="w-full max-w-md space-y-4 rounded-2xl bg-white p-6 shadow">
        <div>
          <h1 className="text-2xl font-bold text-orange-600">Twiggy Genie</h1>
          <p className="text-sm text-gray-500">Order food by chatting. Your diet and allergies are always enforced.</p>
        </div>
        <div className="flex gap-2 text-sm">
          {(["login", "signup", "eval"] as const).map((m) => (
            <button key={m} type="button" onClick={() => setMode(m)}
              className={`rounded-full px-3 py-1 ${mode === m ? "bg-orange-600 text-white" : "bg-gray-100"}`}>
              {m === "login" ? "Log in" : m === "signup" ? "Sign up" : "Quick test user"}
            </button>
          ))}
        </div>
        {mode !== "eval" && (
          <>
            <input className="input" type="email" placeholder="Email" value={email} required
              onChange={(e) => setEmail(e.target.value)} />
            <input className="input" type="password" placeholder="Password (8+ characters)" value={password}
              minLength={mode === "signup" ? 8 : 1} required onChange={(e) => setPassword(e.target.value)} />
          </>
        )}
        {mode === "signup" && (
          <>
            <input className="input" placeholder="Name (optional)" value={name} onChange={(e) => setName(e.target.value)} />
            <input className="input" placeholder="Delivery address (optional)" value={address}
              onChange={(e) => setAddress(e.target.value)} />
          </>
        )}
        {needsProfile && (
          <>
            <div className="grid grid-cols-2 gap-2">
              <select className="input" value={city} onChange={(e) => setCity(e.target.value)} aria-label="City">
                {CITIES.map((c) => <option key={c}>{c}</option>)}
              </select>
              <select className="input" value={diet} onChange={(e) => setDiet(e.target.value as Diet)} aria-label="Diet">
                {DIETS.map((d) => <option key={d}>{d}</option>)}
              </select>
            </div>
            <fieldset>
              <legend className="mb-1 text-sm text-gray-600">Allergies</legend>
              <div className="flex flex-wrap gap-2">
                {ALLERGENS.map((a) => (
                  <label key={a} className={`cursor-pointer rounded-full border px-2 py-0.5 text-sm ${
                    allergens.includes(a) ? "border-red-400 bg-red-50 text-red-700" : "border-gray-200"}`}>
                    <input type="checkbox" className="sr-only" checked={allergens.includes(a)}
                      onChange={() => setAllergens((xs) => xs.includes(a) ? xs.filter((x) => x !== a) : [...xs, a])} />
                    {a.replace("_", " ")}
                  </label>
                ))}
              </div>
            </fieldset>
            <input className="input" type="number" min={1} placeholder="Usual budget in ₹ (optional)" value={budget}
              onChange={(e) => setBudget(e.target.value)} />
          </>
        )}
        {error && <p role="alert" className="rounded bg-red-50 p-2 text-sm text-red-700">{error}</p>}
        <button disabled={busy} className="w-full rounded-lg bg-orange-600 py-2 font-medium text-white disabled:opacity-50">
          {busy ? "…" : mode === "login" ? "Log in" : mode === "signup" ? "Create account" : "Start as test user"}
        </button>
      </form>
    </main>
  );
}
