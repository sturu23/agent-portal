import { Badge } from "@/components/ui/badge";
import { ka } from "@/lib/labels";
import type { TaskStatus } from "@/lib/api";
import { shortModel } from "@/lib/format";
import { cn } from "@/lib/utils";

export const TASK_STATUSES: TaskStatus[] = [
  "backlog",
  "ready",
  "in_progress",
  "checks",
  "review",
  "awaiting_approval",
  "done",
  "blocked",
  "failed",
  "cancelled",
];

const STATUS_STYLE: Record<string, string> = {
  backlog: "border-zinc-500 text-zinc-300",
  ready: "border-sky-600 text-sky-400",
  in_progress: "border-violet-500 bg-violet-500/10 text-violet-300",
  checks: "border-violet-500 text-violet-300",
  review: "border-violet-500 text-violet-300",
  awaiting_approval: "border-amber-500 text-amber-400",
  done: "border-emerald-600 bg-emerald-500/10 text-emerald-400",
  blocked: "border-amber-600 bg-amber-500/10 text-amber-400",
  failed: "border-red-600 bg-red-500/10 text-red-400",
  cancelled: "border-zinc-700 text-zinc-400 line-through",
  // plan statuses
  planning: "border-violet-500 bg-violet-500/10 text-violet-300",
  pending_approval: "border-amber-500 text-amber-400",
  approved: "border-emerald-600 bg-emerald-500/10 text-emerald-400",
  rejected: "border-zinc-500 text-zinc-300",
  smoke: "border-violet-500 bg-violet-500/10 text-violet-300",
  verifying: "border-violet-500 bg-violet-500/10 text-violet-300",
  completed: "border-emerald-600 bg-emerald-500/10 text-emerald-400",
  needs_input: "border-amber-600 bg-amber-500/10 text-amber-400",
  // run statuses
  queued: "border-zinc-500 text-zinc-300",
  running: "border-violet-500 bg-violet-500/10 text-violet-300",
  succeeded: "border-emerald-600 bg-emerald-500/10 text-emerald-400",
  timeout: "border-red-600 text-red-400",
};

export function StatusBadge({ status, className }: { status: string; className?: string }) {
  return (
    <Badge variant="outline" className={cn("font-mono text-[0.8125rem]", STATUS_STYLE[status], className)}>
      {ka(status)}
    </Badge>
  );
}

export function ModelBadge({ model, reason }: { model: string | null | undefined; reason?: string | null }) {
  if (!model) return null;
  return (
    <Badge variant="secondary" className="font-mono text-[0.8125rem]" title={reason ?? undefined}>
      {shortModel(model)}
    </Badge>
  );
}

export function formatCost(usd: string | number | null | undefined): string {
  if (usd == null) return "—";
  const n = Number(usd);
  return n < 0.01 ? `$${n.toFixed(4)}` : `$${n.toFixed(2)}`;
}

export function formatDuration(ms: number | null | undefined): string {
  if (ms == null) return "—";
  const s = Math.round(ms / 1000);
  return s < 60 ? `${s} წმ` : `${Math.floor(s / 60)} წთ ${s % 60} წმ`;
}
