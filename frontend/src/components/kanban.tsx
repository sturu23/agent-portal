"use client";

import { useQuery } from "@tanstack/react-query";
import { CircleAlert } from "lucide-react";
import Link from "next/link";

import { ErrorBox, LoadingRows } from "@/components/page";
import { ModelBadge, StatusBadge } from "@/components/task-bits";
import { api, type Task, type TaskStatus } from "@/lib/api";
import { cn } from "@/lib/utils";

const COLUMNS: { title: string; statuses: TaskStatus[] }[] = [
  { title: "რიგის გარეთ", statuses: ["backlog"] },
  { title: "მზადაა", statuses: ["ready"] },
  { title: "მუშავდება", statuses: ["in_progress", "checks", "review"] },
  { title: "შენ გჭირდება", statuses: ["awaiting_approval", "blocked", "failed"] },
  { title: "დასრულდა", statuses: ["done"] },
];

function TaskCard({ t, agents }: { t: Task; agents: Map<number, string> }) {
  const needsYou = t.status === "blocked" || t.status === "failed";
  return (
    <Link
      href={`/tasks/${t.id}`}
      className={cn(
        "block space-y-1.5 rounded-md border bg-card p-2.5 text-xs transition-colors hover:bg-accent/40",
        needsYou && "border-amber-700/60",
      )}
    >
      <div className="flex items-start justify-between gap-2">
        <span className="font-medium leading-snug">
          <span className="text-muted-foreground">#{t.id}</span> {t.title}
        </span>
        <ModelBadge model={t.model_chosen} reason={t.model_reason} />
      </div>
      <div className="flex flex-wrap items-center gap-1.5 text-muted-foreground">
        <StatusBadge status={t.status} />
        <span>{t.assigned_agent_id ? agents.get(t.assigned_agent_id) : "no agent"}</span>
        {t.complexity != null && <span>· c{t.complexity}</span>}
        {t.review_round > 0 && <span>· review {t.review_round}</span>}
      </div>
      {needsYou && t.blocked_reason && (
        <p className="flex gap-1 text-amber-400">
          <CircleAlert className="mt-px size-3 shrink-0" />
          <span className="line-clamp-2">{t.blocked_reason}</span>
        </p>
      )}
      {t.status === "awaiting_approval" && (
        <p className="text-amber-400">{t.merge_approved_at ? "ერთდება…" : "შენს დასტურს ელოდება"}</p>
      )}
    </Link>
  );
}

export function Kanban({ projectId }: { projectId: number }) {
  const tasks = useQuery({
    queryKey: ["tasks", { project_id: projectId }],
    queryFn: () => api.tasks.list({ project_id: projectId }),
    refetchInterval: 30_000, // safety net next to the live events
  });
  const agents = useQuery({ queryKey: ["agents"], queryFn: api.agents.list });
  if (tasks.isPending) return <LoadingRows rows={4} />;
  if (tasks.isError) return <ErrorBox error={tasks.error} />;
  const names = new Map((agents.data ?? []).map((a) => [a.id, a.name]));
  const visible = tasks.data.filter((t) => t.status !== "cancelled");
  const done = visible.filter((t) => t.status === "done").length;

  return (
    <div className="space-y-3">
      {visible.length > 0 && (
        <div className="flex items-center gap-3 text-xs text-muted-foreground">
          <div className="h-1.5 w-48 overflow-hidden rounded-full bg-muted">
            <div className="h-full bg-emerald-500" style={{ width: `${(100 * done) / visible.length}%` }} />
          </div>
          შესრულდა {done} / {visible.length} ტასკი
        </div>
      )}
      <div className="grid gap-3 md:grid-cols-5">
        {COLUMNS.map((col) => {
          const items = visible
            .filter((t) => col.statuses.includes(t.status))
            .sort((a, b) => a.priority - b.priority || a.id - b.id);
          return (
            <div key={col.title} className="min-w-0 rounded-lg bg-muted/30 p-2">
              <div className="mb-2 flex items-center justify-between px-1 text-xs font-medium text-muted-foreground">
                {col.title}
                <span>{items.length}</span>
              </div>
              <div className="space-y-2">
                {items.map((t) => (
                  <TaskCard key={t.id} t={t} agents={names} />
                ))}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
