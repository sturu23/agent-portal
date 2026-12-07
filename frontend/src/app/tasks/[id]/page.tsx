"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Ban, GitBranch, Play, Square, Undo2 } from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { Suspense, useState } from "react";
import { toast } from "sonner";

import { ErrorBox, LoadingRows, PageHeader } from "@/components/page";
import { DiffView } from "@/components/diff-view";
import { RetryNoteButton } from "@/components/retry-note";
import { formatCost, formatDuration, ModelBadge, StatusBadge } from "@/components/task-bits";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ka } from "@/lib/labels";
import { api, type Run, type RunStep, type Task } from "@/lib/api";
import { formatTokens, timeAgo } from "@/lib/format";
import { cn } from "@/lib/utils";

const RUNNABLE = new Set(["backlog", "failed", "blocked"]);
const ACTIVE = new Set(["in_progress", "checks", "review"]);
const TO_BACKLOG = new Set(["ready", "failed", "blocked", "cancelled"]);
const RESUMABLE = new Set(["checks", "review", "merge"]);
const RUN_KIND: Record<string, string> = {
  dev: "დეველოპერი",
  review: "შემოწმება",
  security: "უსაფრთხოება",
  helper: "შეფასება",
  plan: "დაგეგმვა",
  qa: "ტესტირება",
};
const FEEDBACK_LABEL: Record<string, string> = {
  checks: "ჩავარდნილი ტესტები დეველოპერს დაუბრუნდა",
  review: "შემმოწმებლის შენიშვნები დეველოპერს დაუბრუნდა",
  conflict: "შეერთების კონფლიქტი დეველოპერს დაუბრუნდა",
};

function runTokens(r: Run): number {
  return r.input_tokens + r.output_tokens + r.cache_read_tokens + r.cache_write_tokens;
}

function TaskActions({ task }: { task: Task }) {
  const qc = useQueryClient();
  const act = useMutation({
    mutationFn: (action: "run" | "cancel" | "backlog") =>
      action === "run"
        ? api.tasks.run(task.id)
        : action === "cancel"
          ? api.tasks.cancel(task.id)
          : api.tasks.transition(task.id, "backlog"),
    onSuccess: (t) => {
      qc.setQueryData(["tasks", "detail", t.id], t);
      qc.invalidateQueries({ queryKey: ["tasks"] });
      toast.success(`ტასკი ახლა: ${ka(t.status)}`);
    },
    onError: (e) => toast.error(e.message),
  });
  return (
    <>
      {ACTIVE.has(task.status) && <RetryNoteButton taskId={task.id} />}
      {TO_BACKLOG.has(task.status) && (
        <Button variant="outline" disabled={act.isPending} onClick={() => act.mutate("backlog")}>
          <Undo2 className="size-4" /> რიგიდან ამოღება
        </Button>
      )}
      {(ACTIVE.has(task.status) || ["ready", "backlog", "awaiting_approval"].includes(task.status)) && (
        <Button variant="outline" disabled={act.isPending} onClick={() => act.mutate("cancel")}>
          <Ban className="size-4" /> ტასკის გაუქმება
        </Button>
      )}
      {RUNNABLE.has(task.status) && !(task.status === "backlog" && task.scheduled) && (
        <Button disabled={act.isPending} onClick={() => act.mutate("run")}>
          <Play className="size-4" />{" "}
          {task.status === "backlog"
            ? "გაშვება"
            : task.status === "blocked" && RESUMABLE.has(task.blocked_stage ?? "")
              ? `გაგრძელება: ${ka(task.blocked_stage)}`
              : "ხელახლა გაშვება"}
        </Button>
      )}
    </>
  );
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="min-w-0">
      <div className="text-xs text-muted-foreground">{label}</div>
      <div className="truncate text-sm">{children}</div>
    </div>
  );
}

const STEP_STYLE: Record<string, string> = {
  system: "text-muted-foreground",
  text: "",
  tool_use: "text-violet-300",
  tool_result: "text-muted-foreground",
};

function StepRow({ s }: { s: RunStep }) {
  const body = s.type === "tool_use" ? s.input_excerpt : (s.output_excerpt ?? s.input_excerpt);
  const isError = s.output_excerpt?.startsWith("ERROR:");
  return (
    <div className="flex gap-3 px-4 py-2 text-xs">
      <span className="w-6 shrink-0 text-right font-mono text-muted-foreground">{s.seq}</span>
      <span className={cn("w-24 shrink-0 font-mono", STEP_STYLE[s.type], isError && "text-red-400")}>
        {s.type === "tool_use" ? s.tool_name : s.type.replace("_", " ")}
      </span>
      <pre className="min-w-0 flex-1 whitespace-pre-wrap break-words font-mono text-xs leading-normal">
        {body}
      </pre>
    </div>
  );
}

function RunPanel({ runId }: { runId: number }) {
  const qc = useQueryClient();
  const run = useQuery({
    queryKey: ["run", runId],
    queryFn: () => api.runs.get(runId),
    refetchInterval: (q) => (q.state.data?.status === "running" ? 2_000 : false),
  });
  const cancel = useMutation({
    mutationFn: () => api.runs.cancel(runId),
    onSuccess: (r) => {
      toast[r.requested ? "success" : "info"](r.requested ? "ჩერდება…" : "ეს გაშვება აღარ მუშაობს");
      qc.invalidateQueries({ queryKey: ["run", runId] });
    },
    onError: (e) => toast.error(e.message),
  });
  if (run.isPending) return <LoadingRows rows={3} />;
  if (run.isError) return <ErrorBox error={run.error} />;
  const r = run.data;
  const result = r.result as
    | {
        summary?: string;
        knowledge_notes?: string;
        next_steps?: string[];
        notes?: string[];
        status?: string;
      }
    | null;

  return (
    <div className="space-y-4">
      <Card>
        <CardContent className="grid grid-cols-2 gap-4 sm:grid-cols-6">
          <Field label="სტატუსი"><StatusBadge status={r.status} /></Field>
          <Field label="მოდელი"><ModelBadge model={r.model} reason={r.model_reason} /></Field>
          <Field label="ტოკენი">
            <span title={`in ${r.input_tokens} · cache read ${r.cache_read_tokens} · cache write ${r.cache_write_tokens} · out ${r.output_tokens}`}>
              {formatTokens(runTokens(r))}
            </span>
          </Field>
          <Field label="ღირებულება (პირობითი)">{formatCost(r.cost_usd)}</Field>
          <Field label="ნაბიჯი · ბრძანება">{r.num_turns} · {r.tool_calls}</Field>
          <Field label="ხანგრძლივობა">{formatDuration(r.duration_ms)}</Field>
        </CardContent>
      </Card>

      {r.status === "running" && (
        <Button variant="destructive" size="sm" disabled={cancel.isPending} onClick={() => cancel.mutate()}>
          <Square className="size-3.5" /> გაჩერება
        </Button>
      )}
      {r.error && <ErrorBox error={r.error} />}

      {result && (
        <Card>
          <CardHeader>
            <CardTitle>შედეგი</CardTitle>
          </CardHeader>
          <CardContent className="space-y-3 text-sm">
            <p>
              {(r.kind === "review" || r.kind === "security") && result.status && (
                <StatusBadge status={result.status} className="mr-2" />
              )}
              {result.summary}
            </p>
            {!!result.notes?.length && (
              <ul className="list-disc space-y-0.5 pl-5 font-mono text-xs">
                {result.notes.map((n, i) => (
                  <li key={i}>{n}</li>
                ))}
              </ul>
            )}
            {result.knowledge_notes && (
              <div className="rounded-md border border-sky-900/60 bg-sky-950/30 px-3 py-2">
                <div className="mb-1 text-xs font-medium text-sky-300">შენიშვნები ცოდნის ბაზისთვის</div>
                <p className="text-sm text-sky-100/90">{result.knowledge_notes}</p>
              </div>
            )}
            {!!result.next_steps?.length && (
              <ul className="list-disc space-y-0.5 pl-5 text-muted-foreground">
                {result.next_steps.map((s, i) => (
                  <li key={i}>{s}</li>
                ))}
              </ul>
            )}
            {!!r.files_changed.length && (
              <div className="flex flex-wrap gap-1.5">
                {r.files_changed.map((f) => (
                  <Badge key={f} variant="outline" className="font-mono text-[0.8125rem]">
                    {f}
                  </Badge>
                ))}
              </div>
            )}
          </CardContent>
        </Card>
      )}

      <Card className="gap-0 py-0">
        <CardHeader className="border-b py-3">
          <CardTitle>ნაბიჯები ({r.steps.length})</CardTitle>
        </CardHeader>
        <CardContent className="max-h-[28rem] divide-y overflow-y-auto p-0">
          {r.steps.length === 0 && <p className="px-4 py-3 text-xs text-muted-foreground">ნაბიჯები ჯერ არ არის.</p>}
          {r.steps.map((s) => (
            <StepRow key={s.id} s={s} />
          ))}
        </CardContent>
      </Card>

      {r.diff && (
        <div>
          <h3 className="mb-3 text-lg font-semibold">რა შეიცვალა კოდში</h3>
          <DiffView diff={r.diff} />
        </div>
      )}
    </div>
  );
}

function TaskPageInner() {
  const id = Number(useParams<{ id: string }>().id);
  const task = useQuery({ queryKey: ["tasks", "detail", id], queryFn: () => api.tasks.get(id) });
  const runs = useQuery({
    queryKey: ["task-runs", id],
    queryFn: () => api.tasks.runs(id),
    refetchInterval: (q) => (q.state.data?.some((r) => r.status === "running") ? 3_000 : false),
  });
  const projects = useQuery({ queryKey: ["projects"], queryFn: api.projects.list });
  const agents = useQuery({ queryKey: ["agents"], queryFn: api.agents.list });
  const [selected, setSelected] = useState<number | null>(null);

  if (task.isPending) return <LoadingRows rows={5} />;
  if (task.isError) return <ErrorBox error={task.error} />;
  const t = task.data;
  const runId = selected ?? runs.data?.[0]?.id ?? null;
  const project = projects.data?.find((p) => p.id === t.project_id);
  const agent = agents.data?.find((a) => a.id === t.assigned_agent_id);

  return (
    <>
      <PageHeader
        title={`#${t.id} ${t.title}`}
        description={
          <span className="flex items-center gap-2">
            <StatusBadge status={t.status} />
            {project?.name} · {agent?.name ?? "აგენტი არ ჰყავს"} · პრიორიტეტი: {t.priority}
          </span>
        }
        actions={<TaskActions task={t} />}
      />

      {t.blocked_reason && (t.status === "blocked" || t.status === "failed") && (
        <div className="mb-4 rounded-md border border-amber-700/50 bg-amber-950/30 px-4 py-3 text-sm text-amber-300">
          {t.blocked_reason}
        </div>
      )}
      {t.status === "ready" && t.retry_at && (
        <p className="mb-4 text-sm text-muted-foreground">
          ცდა {t.provider_retries} დაგეგმილია: {new Date(t.retry_at).toLocaleTimeString()}.
        </p>
      )}

      <div className="mb-4 grid gap-4 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <CardHeader>
            <CardTitle>დავალება</CardTitle>
          </CardHeader>
          <CardContent className="space-y-3 text-sm">
            <p className="whitespace-pre-wrap">{t.description || <span className="text-muted-foreground">აღწერა არ არის.</span>}</p>
            {t.acceptance_criteria.length > 0 && (
              <div>
                <div className="mb-1 text-xs font-medium text-muted-foreground">რა უნდა შესრულდეს</div>
                <ul className="list-disc space-y-0.5 pl-5">
                  {t.acceptance_criteria.map((c, i) => (
                    <li key={i}>{c}</li>
                  ))}
                </ul>
              </div>
            )}
          </CardContent>
        </Card>
        <Card>
          <CardContent className="space-y-3">
            <Field label="მოდელი">
              <ModelBadge model={t.model_chosen ?? t.model_override ?? agent?.default_model} reason={t.model_reason} />{" "}
              <span className="text-xs text-muted-foreground">{t.model_reason ?? (t.model_override ? "manual override" : "agent default")}</span>
            </Field>
            <Field label="ბრენჩი">
              {t.branch ? (
                <span className="flex items-center gap-1 font-mono text-xs" title={t.worktree_path ?? undefined}>
                  <GitBranch className="size-3.5" /> {t.branch}
                </span>
              ) : (
                "—"
              )}
            </Field>
            <Field label="ელოდება">
              {t.depends_on?.length
                ? t.depends_on.map((d, i) => (
                    <span key={d}>
                      {i > 0 && ", "}
                      <Link href={`/tasks/${d}`} className="hover:underline">#{d}</Link>
                    </span>
                  ))
                : "—"}
            </Field>
            <Field label="შეფასება">
              {t.complexity != null ? (
                <span title={t.complexity_reason ?? undefined}>
                  სირთულე {t.complexity} · რისკი: {ka(t.risk)}
                  {t.estimated_tokens != null && ` · ~${formatTokens(t.estimated_tokens)} ტოკენი`}
                </span>
              ) : (
                "not scored yet"
              )}
            </Field>
            <Field label="ეტაპები">
              review round {t.review_round} · check attempts {t.check_attempts}
            </Field>
            {t.merged_sha && (
              <Field label="შეერთდა">
                <span className="font-mono text-xs">{t.merged_sha.slice(0, 10)}</span>
              </Field>
            )}
            <Field label="შეიქმნა">{timeAgo(t.created_at)}, ავტორი: {t.created_by}</Field>
          </CardContent>
        </Card>
      </div>

      {t.status === "awaiting_approval" && (
        <div className="mb-4 rounded-md border border-amber-700/50 bg-amber-950/20 px-4 py-3 text-sm text-amber-300">
          {t.merge_approved_at ? (
            "შეერთება დამტკიცდა: ახლა მთავარ ბრენჩში ერთდება."
          ) : (
            <>
              ტესტები და შემოწმება გაიარა. <Link href="/approvals" className="underline">დაამტკიცე შეერთება</Link>.
            </>
          )}
        </div>
      )}
      {(t.feedback || t.checks_output) && (
        <div className="mb-4 grid gap-4 lg:grid-cols-2">
          {t.feedback && (
            <Card>
              <CardHeader>
                <CardTitle>{FEEDBACK_LABEL[t.feedback_kind ?? ""] ?? "შენიშვნა"}</CardTitle>
              </CardHeader>
              <CardContent>
                <pre className="max-h-64 overflow-auto whitespace-pre-wrap font-mono text-xs">{t.feedback}</pre>
              </CardContent>
            </Card>
          )}
          {t.checks_output && (
            <Card>
              <CardHeader>
                <CardTitle>ბოლო ტესტები</CardTitle>
              </CardHeader>
              <CardContent>
                <pre className="max-h-64 overflow-auto whitespace-pre-wrap font-mono text-xs">{t.checks_output}</pre>
              </CardContent>
            </Card>
          )}
        </div>
      )}

      <h2 className="mb-3 text-xl font-semibold">გაშვებები</h2>
      {runs.data?.length === 0 && <p className="text-sm text-muted-foreground">გაშვებები ჯერ არ ყოფილა.</p>}
      {!!runs.data?.length && (
        <>
          <div className="mb-3 flex flex-wrap gap-2">
            {runs.data.map((r) => (
              <button
                key={r.id}
                type="button"
                onClick={() => setSelected(r.id)}
                className={cn(
                  "flex items-center gap-2 rounded-md border px-2.5 py-1.5 text-xs transition-colors",
                  r.id === runId ? "border-primary bg-accent" : "hover:bg-accent/50",
                )}
              >
                <span className="font-mono">
                  #{r.id} {RUN_KIND[r.kind] ?? r.kind}
                </span>
                <StatusBadge status={r.status} />
                <span className="text-muted-foreground">{formatTokens(runTokens(r))}</span>
              </button>
            ))}
          </div>
          {runId && <RunPanel key={runId} runId={runId} />}
        </>
      )}
    </>
  );
}

// useParams() is request-time data; with cacheComponents it must sit under Suspense.
export default function TaskPage() {
  return (
    <>
      <Link href="/tasks" className="mb-3 inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground">
        <ArrowLeft className="size-4" /> ტასკები
      </Link>
      <Suspense fallback={<LoadingRows rows={4} />}>
        <TaskPageInner />
      </Suspense>
    </>
  );
}
