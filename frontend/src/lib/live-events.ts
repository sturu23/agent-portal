"use client";

import { type QueryClient } from "@tanstack/react-query";
import { useSyncExternalStore } from "react";

import { api, type PortalEvent } from "@/lib/api";

export type LiveStatus = "connecting" | "live" | "reconnecting";

const FEED_KEY = ["events", "all"] as const;
const FEED_MAX = 200;

let status: LiveStatus = "connecting";
const listeners = new Set<() => void>();

function setStatus(s: LiveStatus) {
  status = s;
  listeners.forEach((l) => l());
}

export function useLiveStatus(): LiveStatus {
  return useSyncExternalStore(
    (l) => {
      listeners.add(l);
      return () => listeners.delete(l);
    },
    () => status,
    () => "connecting",
  );
}

/** One EventSource for the whole app. The browser reconnects with Last-Event-ID itself. */
export function connectLiveEvents(qc: QueryClient): () => void {
  const source = new EventSource(api.events.streamUrl());
  source.onopen = () => setStatus("live");
  source.onerror = () => setStatus("reconnecting");
  source.addEventListener("event", (msg) => {
    const e = JSON.parse((msg as MessageEvent<string>).data) as PortalEvent;
    qc.setQueryData<PortalEvent[]>(FEED_KEY, (old) =>
      old && !old.some((x) => x.id === e.id) ? [e, ...old].slice(0, FEED_MAX) : old,
    );
    const pipeline = ["checks.", "review.", "merge.", "env.", "approval.", "plan."];
    if (pipeline.some((p) => e.type.startsWith(p))) {
      qc.invalidateQueries({ queryKey: ["tasks"] });
      qc.invalidateQueries({ queryKey: ["approvals"] });
      qc.invalidateQueries({ queryKey: ["plans"] });
    }
    if (e.type.startsWith("task.") || e.type.startsWith("run.")) {
      qc.invalidateQueries({ queryKey: ["tasks"] });
      if (e.task_id) qc.invalidateQueries({ queryKey: ["task-runs", e.task_id] });
      if (e.run_id) qc.invalidateQueries({ queryKey: ["run", e.run_id] });
    }
    if (e.type.startsWith("run.") || e.type.startsWith("worker.")) {
      qc.invalidateQueries({ queryKey: ["worker"] });
    }
  });
  return () => source.close();
}
