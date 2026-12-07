"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";

import { ErrorBox, LoadingRows, PageHeader } from "@/components/page";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { api, type WikiPage } from "@/lib/api";

function PageCard({ page }: { page: WikiPage }) {
  const qc = useQueryClient();
  const [draft, setDraft] = useState<string | null>(null);
  const [history, setHistory] = useState(false);
  const revisions = useQuery({
    queryKey: ["knowledge", "revisions", page.id, page.version],
    queryFn: () => api.knowledge.revisions(page.id),
    enabled: history,
  });
  const done = () => qc.invalidateQueries({ queryKey: ["knowledge"] });
  const save = useMutation({
    mutationFn: () =>
      api.knowledge.save(page.id, { title: page.title, body: draft ?? "", project_id: page.project_id }),
    onSuccess: () => {
      setDraft(null);
      done();
    },
    onError: (e) => toast.error(e.message),
  });
  const explain = useMutation({
    mutationFn: () => api.knowledge.explain({ page_id: page.id }),
    onSuccess: () => {
      toast.success("ახსნა მოთხოვნილია");
      done();
    },
    onError: (e) => toast.error(e.message),
  });
  return (
    <Card>
      <CardHeader>
        <CardTitle>{page.title}</CardTitle>
        <p className="text-xs text-muted-foreground">
          version {page.version} · by {page.updated_by} · {new Date(page.updated_at).toLocaleString()}
        </p>
      </CardHeader>
      <CardContent className="space-y-3">
        {page.pending && <p className="text-sm text-muted-foreground">იწერება…</p>}
        {draft === null ? (
          <div className="max-h-96 overflow-auto text-sm whitespace-pre-wrap">{page.body}</div>
        ) : (
          <Textarea rows={14} value={draft} onChange={(e) => setDraft(e.target.value)} />
        )}
        <div className="flex flex-wrap gap-2">
          {draft === null ? (
            <Button size="sm" variant="outline" onClick={() => setDraft(page.body)}>
              რედაქტირება
            </Button>
          ) : (
            <>
              <Button size="sm" disabled={save.isPending} onClick={() => save.mutate()}>
                შენახვა
              </Button>
              <Button size="sm" variant="ghost" onClick={() => setDraft(null)}>
                გაუქმება
              </Button>
            </>
          )}
          <Button size="sm" variant="ghost" onClick={() => setHistory(!history)}>
            {history ? "ისტორიის დამალვა" : "ისტორია"}
          </Button>
          {page.project_id !== null && !page.slug.startsWith("explain-") && (
            <Button size="sm" variant="ghost" disabled={explain.isPending} onClick={() => explain.mutate()}>
              ამიხსენი
            </Button>
          )}
        </div>
        {history &&
          revisions.data?.map((r) => (
            <details key={r.version} className="text-xs">
              <summary>
                version {r.version} · {r.updated_by} · {new Date(r.created_at).toLocaleString()}
              </summary>
              <div className="mt-1 whitespace-pre-wrap text-muted-foreground">{r.body}</div>
            </details>
          ))}
      </CardContent>
    </Card>
  );
}

function ProjectMemory({ projectId }: { projectId: number }) {
  const qc = useQueryClient();
  const [decision, setDecision] = useState("");
  const [reason, setReason] = useState("");
  const [taskId, setTaskId] = useState("");
  const data = useQuery({
    queryKey: ["knowledge", "project", projectId],
    queryFn: () => api.knowledge.project(projectId),
    refetchInterval: 30_000,
  });
  const done = () => qc.invalidateQueries({ queryKey: ["knowledge"] });
  const onError = (e: Error) => toast.error(e.message);
  const forget = useMutation({ mutationFn: api.knowledge.forgetLesson, onSuccess: done, onError });
  const add = useMutation({
    mutationFn: () => api.knowledge.addDecision(projectId, { decision, reason }),
    onSuccess: () => {
      setDecision("");
      setReason("");
      done();
    },
    onError,
  });
  const explain = useMutation({
    mutationFn: () => api.knowledge.explain({ task_id: Number(taskId) }),
    onSuccess: () => {
      toast.success("ახსნა მოთხოვნილია");
      setTaskId("");
      done();
    },
    onError,
  });
  if (data.isPending) return <LoadingRows rows={3} />;
  if (data.isError) return <ErrorBox error={data.error} />;
  return (
    <div className="grid gap-6 lg:grid-cols-3">
      <Card>
        <CardHeader>
          <CardTitle>გაკვეთილები ({data.data.lessons.length})</CardTitle>
        </CardHeader>
        <CardContent className="space-y-3 text-sm">
          {data.data.lessons.length === 0 && <p className="text-muted-foreground">ჯერ არაფერი შეშლიათ.</p>}
          {data.data.lessons.map((l) => (
            <div key={l.id} className="space-y-1 border-b pb-2">
              <p>{l.text}</p>
              <div className="flex items-center justify-between text-xs text-muted-foreground">
                <span>{l.agent_key}</span>
                <Button size="sm" variant="ghost" onClick={() => forget.mutate(l.id)}>
                  დავიწყება
                </Button>
              </div>
            </div>
          ))}
        </CardContent>
      </Card>
      <Card>
        <CardHeader>
          <CardTitle>გადაწყვეტილებები</CardTitle>
        </CardHeader>
        <CardContent className="space-y-3 text-sm">
          <Input placeholder="გადაწყვეტილება" value={decision} onChange={(e) => setDecision(e.target.value)} />
          <Input placeholder="რატომ" value={reason} onChange={(e) => setReason(e.target.value)} />
          <Button size="sm" disabled={!decision.trim() || add.isPending} onClick={() => add.mutate()}>
            ჩაწერა
          </Button>
          {data.data.decisions.map((d) => (
            <div key={d.id} className="border-b pb-2">
              <p>{d.decision}</p>
              <p className="text-xs text-muted-foreground">
                {d.reason} · {d.decided_by} · {new Date(d.created_at).toLocaleDateString()}
              </p>
            </div>
          ))}
        </CardContent>
      </Card>
      <Card>
        <CardHeader>
          <CardTitle>ცვლილებები</CardTitle>
        </CardHeader>
        <CardContent className="space-y-2 text-sm">
          <div className="flex gap-2">
            <Input placeholder="ტასკის ნომერი" inputMode="numeric" value={taskId} onChange={(e) => setTaskId(e.target.value)} />
            <Button size="sm" disabled={!Number(taskId) || explain.isPending} onClick={() => explain.mutate()}>
              ამიხსენი
            </Button>
          </div>
          <div className="max-h-96 space-y-1 overflow-auto">
            {data.data.changelog.map((c) => (
              <p key={c.id}>
                <span className="text-muted-foreground">#{c.id}</span> {c.title}
              </p>
            ))}
          </div>
        </CardContent>
      </Card>
    </div>
  );
}

export default function KnowledgePage() {
  const [projectId, setProjectId] = useState<number | null>(null);
  const [q, setQ] = useState("");
  const projects = useQuery({ queryKey: ["projects"], queryFn: api.projects.list });
  const selected = projectId ?? projects.data?.[0]?.id ?? null;
  const pages = useQuery({
    queryKey: ["knowledge", "pages", selected, q],
    queryFn: () => api.knowledge.pages(selected, q),
    enabled: selected !== null,
    refetchInterval: 15_000,
  });
  return (
    <>
      <PageHeader
        title="ცოდნა"
        description="რა ააწყო და რა ისწავლა გუნდმა: პროექტის გვერდები, შეცდომებიდან გაკვეთილები, გადაწყვეტილებები და ცვლილებები."
      />
      <div className="mb-6 flex flex-wrap gap-2">
        <select
          aria-label="პროექტი"
          className="rounded-md border bg-background px-3 py-2 text-sm"
          value={selected ?? ""}
          onChange={(e) => setProjectId(Number(e.target.value))}
        >
          {projects.data?.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name}
            </option>
          ))}
        </select>
        <Input className="max-w-xs" placeholder="გვერდებში ძებნა" value={q} onChange={(e) => setQ(e.target.value)} />
      </div>
      {pages.isError && <ErrorBox error={pages.error} />}
      {pages.data?.length === 0 && (
        <p className="mb-6 text-sm text-muted-foreground">
          გვერდები ჯერ არ არის. ბიბლიოთეკარი წერს მათ, როცა გუნდი თავისუფალია (პარამეტრი `wiki`).
        </p>
      )}
      <div className="mb-6 grid gap-6 lg:grid-cols-2">
        {pages.data?.map((p) => (
          <PageCard key={p.id} page={p} />
        ))}
      </div>
      {selected !== null && <ProjectMemory projectId={selected} />}
    </>
  );
}
