"use client";

import { useSyncExternalStore, useState } from "react";
import { tokenStore } from "@/lib/api";
import { AuthScreen } from "./AuthScreen";
import { GenieApp } from "./GenieApp";

const subscribe = (cb: () => void) => {
  window.addEventListener("storage", cb);
  return () => window.removeEventListener("storage", cb);
};

export function Root() {
  // Read the token only on the client, so the prerendered shell never depends on browser storage.
  const stored = useSyncExternalStore(subscribe, () => tokenStore.get(), () => undefined);
  const [epoch, setEpoch] = useState(0);
  if (stored === undefined) return <div className="p-6 text-gray-400">Loading…</div>;
  const token = tokenStore.get();
  return token
    ? <GenieApp key={`app-${epoch}`} onLogout={() => setEpoch((e) => e + 1)} />
    : <AuthScreen onAuthed={() => setEpoch((e) => e + 1)} />;
}
