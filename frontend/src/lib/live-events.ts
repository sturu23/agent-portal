"use client";

import { type QueryClient } from "@tanstack/react-query";
import { useSyncExternalStore } from "react";

import { type ActivityOverview, api, type LiveStepFrame, type PortalEvent } from "@/lib/api";

export type LiveStatus = "connecting" | "live" | "reconnecting";

const FEED_KEY = ["events", "all"] as const;
const FEED_MAX = 200;
export const ACTIVITY_KEY = ["activity", "overview"] as const;

let status: LiveStatus = "connecting";

/** Browser notification for a new demo (permission is asked on the Demos page). */
function notifyDemoReady(e: PortalEvent) {
  if (typeof Notification === "undefined" || Notification.permission !== "granted") return;
  const demoId = (e.data as { demo_id?: number } | null)?.demo_id;
  const n = new Notification("დემო მზადაა", { body: e.message.replace(/^Demo ready: /, ""), tag: `demo-${demoId}` });
  n.onclick = () => {
    window.focus();
    // Not a component (no router here); a full navigation is fine for a notification click.
    // eslint-disable-next-line @next/next/no-location-assign-relative-destination
    if (demoId) window.location.href = `/demos/${demoId}`;
  };
}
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
  source.onopen = () => {
    // After a reconnect (e.g. the API restarted) events may have been missed: refetch all.
    if (status === "reconnecting") qc.invalidateQueries();
    setStatus("live");
  };
  source.onerror = () => setStatus("reconnecting");
  source.addEventListener("event", (msg) => {
    const e = JSON.parse((msg as MessageEvent<string>).data) as PortalEvent;
    qc.setQueryData<PortalEvent[]>(FEED_KEY, (old) =>
      old && !old.some((x) => x.id === e.id) ? [e, ...old].slice(0, FEED_MAX) : old,
    );
    if (["task.", "run.", "checks.", "review.", "merge.", "approval.", "plan.", "agent.", "quick."].some((p) => e.type.startsWith(p))) {
      qc.invalidateQueries({ queryKey: ["activity"] });
    }
    const pipeline = ["checks.", "review.", "merge.", "env.", "approval.", "plan.", "quick."];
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
    if (e.type.startsWith("demo.") || e.type.startsWith("milestone.") || e.type.startsWith("goal.")) {
      qc.invalidateQueries({ queryKey: ["demos"] });
      qc.invalidateQueries({ queryKey: ["plans"] });
      if (e.type === "demo.feedback_tasks") qc.invalidateQueries({ queryKey: ["tasks"] });
    }
    if (e.type === "demo.ready") notifyDemoReady(e);
  });
  // Trace steps of running runs (ephemeral frames, no event id): patch the Activity page
  // in place and refresh an open trace at most every 2 s.
  const lastTraceRefresh = new Map<number, number>();
  source.addEventListener("step", (msg) => {
    const f = JSON.parse((msg as MessageEvent<string>).data) as LiveStepFrame;
    qc.setQueryData<ActivityOverview>(ACTIVITY_KEY, (old) =>
      old && {
        ...old,
        agents: old.agents.map((a) => {
          if (a.current?.run_id !== f.run_id) return a;
          const steps = f.text ? [...a.steps, { seq: f.seq, text: f.text, ts: f.ts }].slice(-3) : a.steps;
          return { ...a, steps, current: { ...a.current, tokens: f.tokens ?? a.current.tokens } };
        }),
      },
    );
    const now = Date.now();
    if (now - (lastTraceRefresh.get(f.run_id) ?? 0) > 2_000) {
      lastTraceRefresh.set(f.run_id, now);
      qc.invalidateQueries({ queryKey: ["run", f.run_id] });
    }
  });
  return () => source.close();
}
