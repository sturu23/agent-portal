"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Trash2 } from "lucide-react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { Suspense, useState } from "react";
import { toast } from "sonner";

import { AutopilotBadge } from "@/components/autopilot";
import { Kanban } from "@/components/kanban";
import { ErrorBox, LoadingRows, PageHeader } from "@/components/page";
import { PipelineSettings } from "@/components/pipeline-settings";
import { PlanPanel } from "@/components/plan-panel";
import { QuickPanel } from "@/components/quick-panel";
import { ProjectForm, toFormValues, toPayload } from "@/components/project-form";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { TaskGraph } from "@/components/task-graph";
import { api } from "@/lib/api";
import { timeAgo } from "@/lib/format";

function ProjectPageInner() {
  const id = Number(useParams<{ id: string }>().id);
  const router = useRouter();
  const qc = useQueryClient();
  const [confirmDelete, setConfirmDelete] = useState(false);

  const project = useQuery({ queryKey: ["projects", id], queryFn: () => api.projects.get(id) });
  const events = useQuery({
    queryKey: ["events", { project_id: id }],
    queryFn: () => api.events.list({ project_id: id, limit: 20 }),
  });

  const update = useMutation({
    mutationFn: (v: Parameters<typeof toPayload>[0]) => api.projects.update(id, toPayload(v)),
    onSuccess: (p) => {
      qc.setQueryData(["projects", id], p);
      qc.invalidateQueries({ queryKey: ["projects"] });
      qc.invalidateQueries({ queryKey: ["events"] });
      toast.success("შენახულია");
    },
    onError: (e) => toast.error(e.message),
  });
  const remove = useMutation({
    mutationFn: () => api.projects.remove(id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["projects"] });
      toast.success("პროექტი წაიშალა");
      router.push("/projects");
    },
    onError: (e) => toast.error(e.message),
  });

  if (project.isPending) return <LoadingRows rows={4} />;
  if (project.isError) return <ErrorBox error={project.error} />;
  const p = project.data;

  return (
    <>
      <Link href="/projects" className="mb-3 inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground">
        <ArrowLeft className="size-4" /> პროექტები
      </Link>
      <PageHeader
        title={p.name}
        description={
          <span className="flex items-center gap-2">
            <span className="font-mono text-xs">{p.repo_path}</span>
            <AutopilotBadge on={p.autopilot} />
          </span>
        }
        actions={
          <Button variant="destructive" onClick={() => setConfirmDelete(true)}>
            <Trash2 className="size-4" /> წაშლა
          </Button>
        }
      />

      <div className="mb-4">
        <QuickPanel projectId={id} />
      </div>

      <Tabs defaultValue="goals">
        <TabsList>
          <TabsTrigger value="goals">მიზნები და გეგმები</TabsTrigger>
          <TabsTrigger value="board">დაფა</TabsTrigger>
          <TabsTrigger value="graph">გრაფი</TabsTrigger>
          <TabsTrigger value="settings">პარამეტრები</TabsTrigger>
          <TabsTrigger value="activity">აქტივობა</TabsTrigger>
        </TabsList>
        <TabsContent value="goals" className="pt-4">
          <PlanPanel projectId={id} />
        </TabsContent>
        <TabsContent value="settings" className="space-y-4 pt-4">
          <PipelineSettings key={`pipe-${p.updated_at}`} project={p} />
          <Card>
            <CardContent>
              <ProjectForm
                key={p.updated_at}
                initial={toFormValues(p)}
                submitLabel="შენახვა"
                pending={update.isPending}
                onSubmit={(v) => update.mutate(v)}
              />
            </CardContent>
          </Card>
        </TabsContent>
        <TabsContent value="graph" className="pt-4">
          <TaskGraph projectId={p.id} />
        </TabsContent>
        <TabsContent value="board" className="pt-4">
          <Kanban projectId={id} />
        </TabsContent>
        <TabsContent value="activity" className="pt-4">
          <Card>
            <CardHeader>
              <CardTitle>ბოლო მოვლენები</CardTitle>
            </CardHeader>
            <CardContent className="space-y-2 text-sm">
              {events.data?.length === 0 && <p className="text-muted-foreground">მოვლენები ჯერ არ არის.</p>}
              {events.data?.map((e) => (
                <div key={e.id} className="flex justify-between gap-4">
                  <span>{e.message}</span>
                  <span className="shrink-0 text-xs text-muted-foreground">{timeAgo(e.ts)}</span>
                </div>
              ))}
            </CardContent>
          </Card>
        </TabsContent>
      </Tabs>

      <Dialog open={confirmDelete} onOpenChange={setConfirmDelete}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>წაიშალოს პროექტი „{p.name}“?</DialogTitle>
            <DialogDescription>
              პორტალიდან წაიშლება პროექტი, მისი ეტაპები, ტასკები და გაშვებები. დისკზე შენი git
              საქაღალდე ხელუხლებელი რჩება.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setConfirmDelete(false)}>
              გაუქმება
            </Button>
            <Button variant="destructive" disabled={remove.isPending} onClick={() => remove.mutate()}>
              პროექტის წაშლა
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}

// useParams() is request-time data; with cacheComponents it must sit under Suspense.
export default function ProjectPage() {
  return (
    <Suspense fallback={<LoadingRows rows={4} />}>
      <ProjectPageInner />
    </Suspense>
  );
}
