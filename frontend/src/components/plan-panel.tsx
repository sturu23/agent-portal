"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, RotateCcw, Sparkles, X } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { ErrorBox } from "@/components/page";
import { ModelBadge, StatusBadge } from "@/components/task-bits";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Textarea } from "@/components/ui/textarea";
import { api, type Plan, type PlanBody } from "@/lib/api";
import { timeAgo } from "@/lib/format";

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
        <CardTitle className="flex items-center justify-between gap-3 text-sm">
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
                        <Badge variant="outline" className="mt-1 border-red-700 text-[10px] text-red-400">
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
        {plan.feedback && plan.status === "rejected" && (
          <p className="text-xs text-muted-foreground">Your note: {plan.feedback}</p>
        )}
        <p className="text-xs text-muted-foreground">Created {timeAgo(plan.created_at)}</p>
      </CardContent>
    </Card>
  );
}

/** Goal box + the project's plans, newest first (the one waiting for me on top). */
export function PlanPanel({ projectId }: { projectId: number }) {
  const qc = useQueryClient();
  const [goal, setGoal] = useState("");
  const plans = useQuery({
    queryKey: ["plans", projectId],
    queryFn: () => api.plans.list(projectId),
    refetchInterval: (q) =>
      q.state.data?.some((p) => p.status === "queued" || p.status === "planning") ? 4_000 : false,
  });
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
  const busy = list.some((p) => ["queued", "planning", "pending_approval"].includes(p.status));
  return (
    <div className="space-y-4">
      <Card>
        <CardHeader>
          <CardTitle className="text-sm">New goal</CardTitle>
        </CardHeader>
        <CardContent className="space-y-2">
          <Textarea
            value={goal}
            onChange={(e) => setGoal(e.target.value)}
            placeholder="What should the team build? e.g. “Add user accounts with email login and a profile page.”"
            rows={3}
          />
          <div className="flex items-center gap-3">
            <Button disabled={!goal.trim() || create.isPending} onClick={() => create.mutate()}>
              <Sparkles className="size-4" /> Plan it
            </Button>
            {busy && <span className="text-xs text-muted-foreground">A plan is already in progress below.</span>}
          </div>
        </CardContent>
      </Card>
      {plans.isError && <ErrorBox error={plans.error} />}
      {list.map((p) => (
        <PlanReview key={p.id} plan={p} />
      ))}
    </div>
  );
}
