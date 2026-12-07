"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Circle, Loader2, Zap } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";
import { toast } from "sonner";

import { ErrorBox } from "@/components/page";
import { RetryNoteButton } from "@/components/retry-note";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Textarea } from "@/components/ui/textarea";
import { ka } from "@/lib/labels";
import { api, type QuickTask } from "@/lib/api";
import { formatTokens } from "@/lib/format";
import { cn } from "@/lib/utils";

const STEPS = [
  { key: "developing", label: "დეველოპერი" },
  { key: "checks", label: "ტესტები" },
  { key: "review", label: "შემოწმება" },
  { key: "merged", label: "შეერთდა" },
] as const;
const STEP_OF: Record<string, number> = {
  queued: -1,
  developing: 0,
  checks: 1,
  review: 2,
  reviewing: 2,
  merging: 3,
  merged: 4,
};
const RUNNING = new Set(["developing", "checks", "review", "reviewing", "merging"]);

function elapsed(q: QuickTask, now: number): string {
  const s = q.finished ? q.elapsed_s : (now - new Date(q.created_at).getTime()) / 1000;
  const n = Math.max(0, Math.round(s));
  return n < 60 ? `${n} წმ` : `${Math.floor(n / 60)} წთ ${String(n % 60).padStart(2, "0")} წმ`;
}

function Steps({ stage }: { stage: string }) {
  const at = STEP_OF[stage];
  if (at === undefined) return null;
  return (
    <div className="flex items-center gap-1 text-xs">
      {STEPS.map((s, i) => {
        const done = i < at || at === 4;
        const now = i === at && at < 4;
        return (
          <span
            key={s.key}
            className={cn(
              "inline-flex items-center gap-1 rounded-full border px-2 py-0.5",
              done && "border-emerald-700 text-emerald-400",
              now && "border-violet-500 bg-violet-500/10 text-violet-300",
              !done && !now && "border-zinc-700 text-zinc-500",
            )}
          >
            {done ? (
              <Check className="size-3" />
            ) : now ? (
              <Loader2 className="size-3 animate-spin" />
            ) : (
              <Circle className="size-3" />
            )}
            {s.label}
          </span>
        );
      })}
    </div>
  );
}

const END_STYLE: Record<string, string> = {
  blocked: "text-amber-400",
  failed: "text-red-400",
  cancelled: "text-zinc-400",
  converted: "text-sky-400",
};

function QuickRow({ q, now }: { q: QuickTask; now: number }) {
  const running = RUNNING.has(q.stage);
  return (
    <div className="space-y-1.5 border-b border-border/60 py-3 last:border-0">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Link href={`/tasks/${q.id}`} className="font-medium hover:underline">
          #{q.id} {q.title}
        </Link>
        <span className="flex items-center gap-3 font-mono text-xs text-muted-foreground">
          <span title="რამდენი დრო გავიდა გაგზავნიდან">{elapsed(q, now)}</span>
          <span title={`${q.tokens.toLocaleString()} ტოკენი (ქეშიდან წაკითხული 10%-ად ითვლება)`}>
            {formatTokens(q.effective_tokens)} ტოკენი
          </span>
        </span>
      </div>
      <div className="flex flex-wrap items-center justify-between gap-2">
        {q.stage in END_STYLE ? (
          <span className={cn("text-sm", END_STYLE[q.stage])}>
            {q.stage === "converted" ? (
              <>სწრაფი რეჟიმისთვის დიდია: მიზნად დაიგეგმა (გეგმა #{q.plan_id}, ნახე მიზნები)</>
            ) : (
              <>
                {ka(q.stage)}
                {q.blocked_reason ? `: ${q.blocked_reason}` : ""}
              </>
            )}
          </span>
        ) : (
          <Steps stage={q.stage} />
        )}
        {running && <RetryNoteButton taskId={q.id} size="sm" />}
      </div>
      {running && (q.last_step || q.last_event) && (
        <p className="truncate font-mono text-xs text-muted-foreground">{q.last_step ?? q.last_event}</p>
      )}
    </div>
  );
}

/** Quick mode: one instruction → developer (Sonnet) → checks → Haiku review → auto-merge. */
export function QuickPanel({ projectId }: { projectId: number }) {
  const qc = useQueryClient();
  const [text, setText] = useState("");
  const [now, setNow] = useState(() => Date.now());
  const list = useQuery({
    queryKey: ["tasks", "quick", projectId],
    queryFn: () => api.quick.list(projectId),
    // Live events refresh it on every stage change; poll too for the agent's latest step.
    refetchInterval: (q) => (q.state.data?.some((t) => !t.finished) ? 3000 : false),
  });
  const active = list.data?.some((t) => !t.finished) ?? false;
  useEffect(() => {
    if (!active) return;
    const id = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(id);
  }, [active]);
  const create = useMutation({
    mutationFn: () => api.quick.create(projectId, text),
    onSuccess: (q) => {
      qc.invalidateQueries({ queryKey: ["tasks"] });
      toast.success(`სწრაფი ცვლილება #${q.id} რიგშია`);
      setText("");
    },
    onError: (e) => toast.error(e.message),
  });
  const send = () => text.trim() && !create.isPending && create.mutate();

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <Zap className="size-4 text-amber-400" /> სწრაფი ცვლილება
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        <div className="flex flex-col gap-2 sm:flex-row sm:items-end">
          <Textarea
            rows={2}
            value={text}
            placeholder="ერთი პატარა ცვლილება, მაგ. „ღილაკს Save-ის ნაცვლად „შენახვა“ დააწერე“. Ctrl+Enter აგზავნის."
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) send();
            }}
          />
          <Button disabled={!text.trim() || create.isPending} onClick={send}>
            <Zap className="size-4" /> გაშვება
          </Button>
        </div>
        <p className="text-xs text-muted-foreground">
          ერთი დეველოპერი (Sonnet) ცალკე ბრენჩზე → ტესტები → შემოწმება (Haiku) → ავტომატური შეერთება. CTO არ გეგმავს; თუ საქმე დიდი აღმოჩნდა, ჩვეულებრივ მიზნად იქცევა.
        </p>
        {list.isError && <ErrorBox error={list.error} />}
        {list.data && list.data.length > 0 && (
          <div>
            {list.data.slice(0, 8).map((q) => (
              <QuickRow key={q.id} q={q} now={now} />
            ))}
          </div>
        )}
      </CardContent>
    </Card>
  );
}
