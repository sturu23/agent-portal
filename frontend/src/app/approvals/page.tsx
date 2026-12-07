"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, CheckCheck, FileDiff, X } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";

import { DiffView } from "@/components/diff-view";
import { ErrorBox, LoadingRows, PageHeader } from "@/components/page";
import { StatusBadge } from "@/components/task-bits";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { ka } from "@/lib/labels";
import { api, type Approval } from "@/lib/api";
import { timeAgo } from "@/lib/format";

const KIND_LABEL: Record<string, string> = {
  plan: "გეგმა",
  merge: "შეერთება",
  cost: "ძვირი გაშვება",
  opus: "Opus ლიმიტს ზემოთ",
  blocked: "გაჭედილი",
};

type Payload = {
  message?: string;
  files_changed?: string[];
  review?: string;
  branch?: string;
  estimated_tokens?: number;
};

function MergeDiff({ runId }: { runId: number }) {
  const run = useQuery({ queryKey: ["run", runId], queryFn: () => api.runs.get(runId) });
  if (run.isPending) return <LoadingRows rows={2} />;
  if (run.isError) return <ErrorBox error={run.error} />;
  return <DiffView diff={run.data.diff ?? ""} className="max-h-[32rem] overflow-y-auto" />;
}

function ApprovalCard({ a }: { a: Approval }) {
  const qc = useQueryClient();
  const [note, setNote] = useState("");
  const [showDiff, setShowDiff] = useState(false);
  const p = (a.payload ?? {}) as Payload;
  const decide = useMutation({
    mutationFn: (approve: boolean) => api.approvals.decide(a.id, approve, note),
    onSuccess: (r) => {
      qc.invalidateQueries({ queryKey: ["approvals"] });
      qc.invalidateQueries({ queryKey: ["tasks"] });
      qc.invalidateQueries({ queryKey: ["plans"] });
      toast.success(`${KIND_LABEL[r.kind]}: ${ka(r.status)}`);
    },
    onError: (e) => toast.error(e.message),
  });

  return (
    <Card>
      <CardContent className="space-y-3 text-sm">
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0 space-y-1">
            <div className="flex items-center gap-2">
              <Badge variant="outline" className="text-[0.8125rem]">
                {KIND_LABEL[a.kind] ?? a.kind}
              </Badge>
              <span className="text-xs text-muted-foreground">{timeAgo(a.created_at)}</span>
            </div>
            <p className="font-medium">{p.message}</p>
            <div className="flex gap-3 text-xs text-muted-foreground">
              {a.task_id && (
                <Link href={`/tasks/${a.task_id}`} className="hover:underline">
                  Task #{a.task_id} {a.task_title}
                </Link>
              )}
              {a.plan_id && a.project_id && (
                <Link href={`/projects/${a.project_id}`} className="hover:underline">
                  Review the plan in its project →
                </Link>
              )}
              {p.branch && <span className="font-mono">{p.branch}</span>}
            </div>
          </div>
          {a.status !== "pending" && <StatusBadge status={a.status} />}
        </div>

        {p.review && <p className="text-xs text-muted-foreground">შემმოწმებელი: {p.review}</p>}
        {!!p.files_changed?.length && (
          <div className="flex flex-wrap gap-1.5">
            {p.files_changed.map((f) => (
              <Badge key={f} variant="outline" className="font-mono text-[0.8125rem]">
                {f}
              </Badge>
            ))}
          </div>
        )}
        {a.kind === "merge" && a.run_id && (
          <>
            <Button size="sm" variant="ghost" onClick={() => setShowDiff(!showDiff)}>
              <FileDiff className="size-3.5" /> {showDiff ? "ცვლილებების დამალვა" : "ცვლილებების ნახვა"}
            </Button>
            {showDiff && <MergeDiff runId={a.run_id} />}
          </>
        )}

        {a.status === "pending" && (
          <div className="flex flex-wrap items-center gap-2">
            <Input
              value={note}
              onChange={(e) => setNote(e.target.value)}
              placeholder={a.kind === "merge" ? "შენიშვნა (უარის შემთხვევაში დეველოპერს მიუვა)" : "შენიშვნა (არასავალდებულო)"}
              className="h-8 max-w-md flex-1 text-xs"
            />
            <Button size="sm" disabled={decide.isPending} onClick={() => decide.mutate(true)}>
              <Check className="size-3.5" /> დამტკიცება
            </Button>
            <Button size="sm" variant="outline" disabled={decide.isPending} onClick={() => decide.mutate(false)}>
              <X className="size-3.5" /> უარყოფა
            </Button>
          </div>
        )}
        {a.note && a.status !== "pending" && <p className="text-xs text-muted-foreground">შენიშვნა: {a.note}</p>}
      </CardContent>
    </Card>
  );
}

export default function ApprovalsPage() {
  const qc = useQueryClient();
  const pending = useQuery({
    queryKey: ["approvals", "pending"],
    queryFn: () => api.approvals.list({ status: "pending" }),
  });
  const recent = useQuery({
    queryKey: ["approvals", "recent"],
    queryFn: () => api.approvals.list(),
  });
  const approveAll = useMutation({
    mutationFn: () => api.approvals.approveAll("merge"),
    onSuccess: (r) => {
      qc.invalidateQueries({ queryKey: ["approvals"] });
      qc.invalidateQueries({ queryKey: ["tasks"] });
      toast.success(`დამტკიცდა ${r.approved.length} შეერთება`);
    },
    onError: (e) => toast.error(e.message),
  });

  const merges = pending.data?.filter((a) => a.kind === "merge").length ?? 0;
  const decided = (recent.data ?? []).filter((a) => a.status !== "pending").slice(0, 20);

  return (
    <>
      <PageHeader
        title="დასტურები"
        description="აქ არის ის, რაც შენს გადაწყვეტილებას ელოდება: გეგმები, შეერთება, ძვირი საქმე და კითხვები."
        actions={
          merges > 1 && (
            <Button disabled={approveAll.isPending} onClick={() => approveAll.mutate()}>
              <CheckCheck className="size-4" /> ყველა შეერთების დამტკიცება ({merges})
            </Button>
          )
        }
      />
      {pending.isPending && <LoadingRows rows={3} />}
      {pending.isError && <ErrorBox error={pending.error} />}
      {pending.data?.length === 0 && (
        <p className="rounded-lg border border-dashed py-10 text-center text-sm text-muted-foreground">
          შენგან არაფერს ელოდებიან.
        </p>
      )}
      <div className="space-y-3">
        {pending.data?.map((a) => (
          <ApprovalCard key={a.id} a={a} />
        ))}
      </div>

      {decided.length > 0 && (
        <>
          <h2 className="mb-3 mt-10 text-xl font-semibold">ბოლო გადაწყვეტილებები</h2>
          <div className="divide-y rounded-lg border text-sm">
            {decided.map((a) => {
              const p = (a.payload ?? {}) as Payload;
              return (
                <div key={a.id} className="flex items-center justify-between gap-4 px-4 py-2">
                  <span className="min-w-0 truncate">
                    <span className="text-muted-foreground">{KIND_LABEL[a.kind]}:</span> {p.message}
                  </span>
                  <span className="flex shrink-0 items-center gap-2 text-xs text-muted-foreground">
                    <StatusBadge status={a.status} />
                    {a.decided_at && timeAgo(a.decided_at)}
                  </span>
                </div>
              );
            })}
          </div>
        </>
      )}
    </>
  );
}
