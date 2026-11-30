"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Trash2 } from "lucide-react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { Suspense, useState } from "react";
import { toast } from "sonner";

import { ComingSoon, ErrorBox, LoadingRows, PageHeader } from "@/components/page";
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
      toast.success("Saved");
    },
    onError: (e) => toast.error(e.message),
  });
  const remove = useMutation({
    mutationFn: () => api.projects.remove(id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["projects"] });
      toast.success("Project deleted");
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
        <ArrowLeft className="size-4" /> Projects
      </Link>
      <PageHeader
        title={p.name}
        description={<span className="font-mono text-xs">{p.repo_path}</span>}
        actions={
          <Button variant="destructive" onClick={() => setConfirmDelete(true)}>
            <Trash2 className="size-4" /> Delete
          </Button>
        }
      />

      <Tabs defaultValue="settings">
        <TabsList>
          <TabsTrigger value="settings">Settings</TabsTrigger>
          <TabsTrigger value="board">Board</TabsTrigger>
          <TabsTrigger value="activity">Activity</TabsTrigger>
        </TabsList>
        <TabsContent value="settings" className="pt-4">
          <Card>
            <CardContent>
              <ProjectForm
                key={p.updated_at}
                initial={toFormValues(p)}
                submitLabel="Save changes"
                pending={update.isPending}
                onSubmit={(v) => update.mutate(v)}
              />
            </CardContent>
          </Card>
        </TabsContent>
        <TabsContent value="board" className="pt-4">
          <ComingSoon
            phase={3}
            what="Milestones timeline, progress, kanban and the CTO's standup report."
          />
        </TabsContent>
        <TabsContent value="activity" className="pt-4">
          <Card>
            <CardHeader>
              <CardTitle className="text-sm">Recent activity</CardTitle>
            </CardHeader>
            <CardContent className="space-y-2 text-sm">
              {events.data?.length === 0 && <p className="text-muted-foreground">No events yet.</p>}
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
            <DialogTitle>Delete project “{p.name}”?</DialogTitle>
            <DialogDescription>
              This removes the project and its milestones, tasks and runs from the portal. Your git
              repository on disk is not touched.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setConfirmDelete(false)}>
              Cancel
            </Button>
            <Button variant="destructive" disabled={remove.isPending} onClick={() => remove.mutate()}>
              Delete project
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
