"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, CircleCheck, CircleX, Clock, Loader2, RotateCcw, Sparkles, X } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { DemoCard } from "@/components/demo-view";
import { ErrorBox } from "@/components/page";
import { ModelBadge, StatusBadge } from "@/components/task-bits";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Textarea } from "@/components/ui/textarea";
import { WorkerPausedBanner } from "@/components/worker-paused-banner";
import { api, type Plan, type PlanBody } from "@/lib/api";
import { timeAgo } from "@/lib/format";
import { cn } from "@/lib/utils";

/** Mirrors the default router rules (Settings → router) for a preview; the worker decides. */
function previewModel(complexity: number, risk: string): string {
  if (complexity <= 2 && risk === "low") return "claude-haiku-5-5";
  if (complexity <= 4 && risk !== "high") return "claude-sonnet-5-5";
  return "claude-opus-5-5";
}

const RISK_STYLE: Record<string, string> = {
  low: "text-emerald-400",
  medium: "text-amber-400",
  high: "text-red-400",
};

function PlanReview({ plan }: { plan: Plan }) {
  const qc = useQueryClient();
  const [note, setNote] = useState("");
  const body = (plan.plan ?? {}) as PlanBody;
  const tasks = body.tasks ?? [];
  const milestones = Object.fromEntries((body.milestones ?? []).map((m) => [m.key, m.title]));

  const decide = useMutation({
    mutationFn: (approve: boolean) => api.approvals.decide(plan.approval_id!, approve, note),
    onSuccess: (_, approve) => {
      qc.invalidateQueries({ queryKey: ["plans"] });
      qc.invalidateQueries({ queryKey: ["tasks"] });
      qc.invalidateQueries({ queryKey: ["approvals"] });
      toast.success(
        approve
          ? `Plan approved: ${tasks.length} tasks scheduled`
          : note
            ? "Plan rejected; the CTO plans again with your note"
            : "Plan rejected",
      );
      setNote("");
    },
    onError: (e) => toast.error(e.message),
  });
  const retry = useMutation({
    mutationFn: () => api.plans.retry(plan.id),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["plans"] }),
    onError: (e) => toast.error(e.message),
  });

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center justify-between gap-3">
          <span className="min-w-0 truncate">
            Plan #{plan.id}
            {plan.revision > 1 && ` (revision ${plan.revision})`}: {plan.goal}
          </span>
          <StatusBadge status={plan.status} />
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-4 text-sm">
        {(plan.status === "queued" || plan.status === "planning") && (
          <p className="text-muted-foreground">
            {plan.status === "queued" ? "Waiting for the worker…" : "The CTO is planning…"}
          </p>
        )}
        {plan.error && <ErrorBox error={plan.error} />}
        {plan.status === "failed" && (
          <Button size="sm" variant="outline" disabled={retry.isPending} onClick={() => retry.mutate()}>
            <RotateCcw className="size-3.5" /> Plan again
          </Button>
        )}
        {body.summary && <p>{body.summary}</p>}

        {tasks.length > 0 && (
          <div className="overflow-x-auto rounded-md border">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="w-10">#</TableHead>
                  <TableHead>Task</TableHead>
                  <TableHead>Agent</TableHead>
                  <TableHead>Model</TableHead>
                  <TableHead>Score</TableHead>
                  <TableHead>After</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {tasks.map((t) => (
                  <TableRow key={t.key} className="align-top">
                    <TableCell className="font-mono text-xs text-muted-foreground">{t.key}</TableCell>
                    <TableCell className="max-w-md whitespace-normal">
                      <div className="font-medium">{t.title}</div>
                      {t.milestone && milestones[t.milestone] && (
                        <div className="text-xs text-muted-foreground">{milestones[t.milestone]}</div>
                      )}
                      {!!t.acceptance_criteria?.length && (
                        <ul className="mt-1 list-disc pl-4 text-xs text-muted-foreground">
                          {t.acceptance_criteria.map((c, i) => (
                            <li key={i}>{c}</li>
                          ))}
                        </ul>
                      )}
                      {t.labels?.includes("sensitive") && (
                        <Badge variant="outline" className="mt-1 border-red-700 text-[0.8125rem] text-red-400">
                          sensitive
                        </Badge>
                      )}
                    </TableCell>
                    <TableCell className="font-mono text-xs">{t.agent}</TableCell>
                    <TableCell>
                      <ModelBadge model={previewModel(t.complexity, t.risk)} reason={t.reason} />
                    </TableCell>
                    <TableCell className="whitespace-normal text-xs" title={t.reason}>
                      c{t.complexity} · <span className={RISK_STYLE[t.risk]}>{t.risk}</span>
                      {t.reason && <div className="text-muted-foreground">{t.reason}</div>}
                    </TableCell>
                    <TableCell className="font-mono text-xs text-muted-foreground">
                      {t.depends_on?.join(", ") || "—"}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        )}

        {plan.status === "pending_approval" && plan.approval_id && (
          <div className="space-y-2">
            <Textarea
              value={note}
              onChange={(e) => setNote(e.target.value)}
              placeholder="Optional note. Rejecting with a note makes the CTO plan again with it."
              rows={2}
            />
            <div className="flex gap-2">
              <Button disabled={decide.isPending} onClick={() => decide.mutate(true)}>
                <Check className="size-4" /> Approve plan · start {tasks.length} tasks
              </Button>
              <Button variant="outline" disabled={decide.isPending} onClick={() => decide.mutate(false)}>
                <X className="size-4" /> {note ? "Reject & re-plan" : "Reject"}
              </Button>
            </div>
          </div>
        )}
        <PlanDemos plan={plan} />
        {plan.feedback && plan.status === "rejected" && (
          <p className="text-xs text-muted-foreground">Your note: {plan.feedback}</p>
        )}
        <p className="text-xs text-muted-foreground">Created {timeAgo(plan.created_at)}</p>
      </CardContent>
    </Card>
  );
}

/** Demo cards of a plan (its milestones and the goal), newest first. */
function PlanDemos({ plan }: { plan: Plan }) {
  const demos = useQuery({
    queryKey: ["demos", "list", { plan_id: plan.id }],
    queryFn: () => api.demos.list({ plan_id: plan.id }),
    enabled: ["approved", "smoke", "verifying", "completed", "needs_input"].includes(plan.status),
  });
  if (!demos.data?.length) return null;
  return (
    <div className="space-y-2">
      <h4 className="text-sm font-semibold">Demos</h4>
      {demos.data.map((d) => (
        <DemoCard key={d.id} demo={d} />
      ))}
    </div>
  );
}

function PlanStatusLine({ plan, paused }: { plan: Plan; paused: boolean }) {
  const qc = useQueryClient();
  const retry = useMutation({
    mutationFn: () => api.plans.retry(plan.id),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["plans"] }),
    onError: (e) => toast.error(e.message),
  });
  const n = ((plan.plan ?? {}) as PlanBody).tasks?.length ?? 0;
  const box = "flex flex-wrap items-center gap-2 rounded-md border px-3 py-2 text-sm";
  switch (plan.status) {
    case "queued":
      return (
        <div className={cn(box, paused ? "border-amber-700/60 text-amber-300" : "text-muted-foreground")}>
          <Clock className="size-4" />
          {paused
            ? "Waiting: the worker is paused, planning starts when it resumes."
            : "Queued: the CTO starts in a moment…"}
        </div>
      );
    case "planning":
      return (
        <div className={cn(box, "border-violet-700/60 text-violet-200")}>
          <Loader2 className="size-4 animate-spin" /> The CTO is planning… (usually 1–3 minutes)
        </div>
      );
    case "pending_approval":
      return (
        <div className={cn(box, "border-emerald-700/60 text-emerald-300")}>
          <CircleCheck className="size-4" /> Plan ready: {n} tasks. Review it below and approve to start the team.
        </div>
      );
    case "approved":
      return (
        <div className={cn(box, "text-emerald-300")}>
          <CircleCheck className="size-4" /> Plan approved: {n} tasks created
          {plan.rounds > 0 && ` + follow-up round ${plan.rounds}`}. Follow them on the Board tab
          {paused && <span className="text-amber-300"> (worker paused: nothing runs until it resumes)</span>}.
        </div>
      );
    case "smoke":
      return (
        <div className={cn(box, "border-violet-700/60 text-violet-200")}>
          <Loader2 className="size-4 animate-spin" /> All tasks are merged: QA is starting the app to smoke-check it…
        </div>
      );
    case "verifying":
      return (
        <div className={cn(box, "border-violet-700/60 text-violet-200")}>
          <Loader2 className="size-4 animate-spin" /> All tasks are closed: the CTO is checking the goal
          {plan.rounds > 0 && ` (after ${plan.rounds} follow-up round${plan.rounds > 1 ? "s" : ""})`}…
        </div>
      );
    case "completed":
      return (
        <div className={cn(box, "text-emerald-300")}>
          <CircleCheck className="size-4" /> Goal complete
          {plan.verification?.summary ? `: ${String(plan.verification.summary)}` : "."}
        </div>
      );
    case "needs_input":
      return (
        <div className={cn(box, "border-amber-700/60 text-amber-300")}>
          <CircleX className="size-4" /> Needs your decision: {plan.error ?? "see Approvals"}. Answer it under Approvals.
        </div>
      );
    case "failed":
      return (
        <div className={cn(box, "border-red-800/60 text-red-300")}>
          <CircleX className="size-4" /> Planning failed: {plan.error ?? "unknown error"}
          <Button size="sm" variant="outline" className="ml-auto" disabled={retry.isPending} onClick={() => retry.mutate()}>
            <RotateCcw className="size-3.5" /> Try again
          </Button>
        </div>
      );
    case "rejected":
      return (
        <div className={cn(box, "text-muted-foreground")}>
          <CircleX className="size-4" /> Plan rejected. Give a new goal, or reject with a note to re-plan.
        </div>
      );
    default:
      return null;
  }
}

/** Goal box + planning status + the project's plans, newest first. */
export function PlanPanel({ projectId }: { projectId: number }) {
  const qc = useQueryClient();
  const [goal, setGoal] = useState("");
  const plans = useQuery({
    queryKey: ["plans", projectId],
    queryFn: () => api.plans.list(projectId),
    refetchInterval: (q) =>
      q.state.data?.some((p) => p.status === "queued" || p.status === "planning" || p.status === "verifying" || p.status === "smoke") ? 4_000 : false,
  });
  const worker = useQuery({ queryKey: ["worker"], queryFn: api.worker.status, refetchInterval: 15_000 });
  const create = useMutation({
    mutationFn: () => api.plans.create(projectId, goal),
    onSuccess: () => {
      setGoal("");
      qc.invalidateQueries({ queryKey: ["plans", projectId] });
      toast.success("Goal sent to the CTO");
    },
    onError: (e) => toast.error(e.message),
  });

  const list = plans.data ?? [];
  const latest = list[0];
  const paused = !!worker.data?.paused;
  return (
    <div className="space-y-4">
      <WorkerPausedBanner />
      <Card className="border-primary/40">
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-xl">
            <Sparkles className="size-5 text-violet-400" /> Give the CTO a goal
          </CardTitle>
          <p className="text-sm text-muted-foreground">
            Describe what you want built. The CTO reads the repo, splits it into tasks for the team and
            shows you the plan. Nothing runs until you approve it.
          </p>
        </CardHeader>
        <CardContent className="space-y-3">
          <Textarea
            value={goal}
            onChange={(e) => setGoal(e.target.value)}
            placeholder={
              "e.g. Build a small web app that reads Georgian text aloud.\n- FastAPI backend with edge-tts\n- One simple page: paste text, press play"
            }
            rows={6}
            className="text-sm"
            onKeyDown={(e) => {
              if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && goal.trim()) create.mutate();
            }}
          />
          <div className="flex flex-wrap items-center gap-3">
            <Button size="lg" disabled={!goal.trim() || create.isPending} onClick={() => create.mutate()}>
              {create.isPending ? <Loader2 className="size-4 animate-spin" /> : <Sparkles className="size-4" />}
              Start planning
            </Button>
            <span className="text-xs text-muted-foreground">Ctrl+Enter</span>
          </div>
          {latest && <PlanStatusLine plan={latest} paused={paused} />}
        </CardContent>
      </Card>
      {plans.isError && <ErrorBox error={plans.error} />}
      {list.length > 0 && <h3 className="pt-4 text-xl font-semibold">Plans</h3>}
      {list.map((p) => (
        <PlanReview key={p.id} plan={p} />
      ))}
    </div>
  );
}
