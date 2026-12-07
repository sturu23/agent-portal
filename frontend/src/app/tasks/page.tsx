"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Ban, Play, Plus } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";

import { ErrorBox, LoadingRows, PageHeader } from "@/components/page";
import { ModelBadge, StatusBadge, TASK_STATUSES } from "@/components/task-bits";
import { TaskForm } from "@/components/task-form";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { ka } from "@/lib/labels";
import { ApiError, api, type Task, type TaskCreate, type TaskStatus } from "@/lib/api";

const ALL = "all";
const OPEN: TaskStatus[] = TASK_STATUSES.filter((s) => s !== "done" && s !== "cancelled");
const RUNNABLE = new Set(["backlog", "failed", "blocked"]);
const ACTIVE = new Set(["in_progress", "checks", "review"]);

export default function TasksPage() {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [project, setProject] = useState(ALL);
  const [status, setStatus] = useState("open");

  const projects = useQuery({ queryKey: ["projects"], queryFn: api.projects.list });
  const agents = useQuery({ queryKey: ["agents"], queryFn: api.agents.list });
  const filter = {
    project_id: project === ALL ? undefined : Number(project),
    status: status === ALL ? undefined : status === "open" ? OPEN : [status as TaskStatus],
  };
  const tasks = useQuery({ queryKey: ["tasks", filter], queryFn: () => api.tasks.list(filter) });

  const refresh = () => qc.invalidateQueries({ queryKey: ["tasks"] });
  const create = useMutation({
    mutationFn: api.tasks.create,
    onSuccess: (t) => {
      refresh();
      toast.success(`ტასკი #${t.id} შეიქმნა${t.status === "ready" ? " და რიგში ჩადგა" : ""}`);
      setOpen(false);
    },
    onError: (e, body: TaskCreate) => {
      if (e instanceof ApiError && e.status === 409) {
        toast.error(e.message, {
          action: { label: "მაინც შექმნა", onClick: () => create.mutate({ ...body, allow_duplicate: true }) },
        });
      } else toast.error(e.message);
    },
  });
  const act = useMutation({
    mutationFn: ({ t, action }: { t: Task; action: "run" | "cancel" }) =>
      action === "run" ? api.tasks.run(t.id) : api.tasks.cancel(t.id),
    onSuccess: (t) => {
      refresh();
      toast.success(`ტასკი #${t.id}: ${ka(t.status)}`);
    },
    onError: (e) => toast.error(e.message),
  });

  const projectName = new Map(projects.data?.map((p) => [p.id, p.name]));
  const agentName = new Map(agents.data?.map((a) => [a.id, a.name]));

  return (
    <>
      <PageHeader
        title="ტასკები"
        description="შექმენი ტასკი, მიეცი აგენტს და გაუშვი. თითო გაშვება ცალკე ასლში მუშაობს."
        actions={
          <Button onClick={() => setOpen(true)} disabled={!projects.data?.length}>
            <Plus className="size-4" /> ახალი ტასკი
          </Button>
        }
      />

      <div className="mb-4 flex gap-2">
        <Select value={project} onValueChange={(v) => v && setProject(v)}>
          <SelectTrigger className="w-48">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={ALL}>ყველა პროექტი</SelectItem>
            {projects.data?.map((p) => (
              <SelectItem key={p.id} value={String(p.id)}>
                {p.name}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Select value={status} onValueChange={(v) => v && setStatus(v)}>
          <SelectTrigger className="w-44">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="open">დაუსრულებელი</SelectItem>
            <SelectItem value={ALL}>ყველა სტატუსი</SelectItem>
            {TASK_STATUSES.map((s) => (
              <SelectItem key={s} value={s}>
                {ka(s)}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>

      {projects.data?.length === 0 && (
        <div className="rounded-lg border border-dashed py-12 text-center text-sm text-muted-foreground">
          ჯერ შექმენი <Link href="/projects" className="underline">პროექტი</Link>.
        </div>
      )}
      {tasks.isPending && <LoadingRows rows={5} />}
      {tasks.isError && <ErrorBox error={tasks.error} />}
      {tasks.data?.length === 0 && !!projects.data?.length && (
        <p className="text-sm text-muted-foreground">ტასკები არ მოიძებნა.</p>
      )}
      {!!tasks.data?.length && (
        <Card className="py-0">
          <CardContent className="p-0">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="w-14">#</TableHead>
                  <TableHead>სათაური</TableHead>
                  <TableHead>აგენტი</TableHead>
                  <TableHead>სტატუსი</TableHead>
                  <TableHead className="w-10">P</TableHead>
                  <TableHead>მოდელი</TableHead>
                  <TableHead className="w-24" />
                </TableRow>
              </TableHeader>
              <TableBody>
                {tasks.data.map((t) => (
                  <TableRow key={t.id}>
                    <TableCell className="font-mono text-xs text-muted-foreground">{t.id}</TableCell>
                    <TableCell className="max-w-80">
                      <Link href={`/tasks/${t.id}`} className="block truncate font-medium hover:underline">
                        {t.title}
                      </Link>
                      <div className="truncate text-xs text-muted-foreground">
                        {projectName.get(t.project_id)}
                        {!!t.depends_on?.length && ` · after ${t.depends_on.map((d) => `#${d}`).join(", ")}`}
                        {t.status === "backlog" && t.scheduled && " · სხვა ტასკს ელოდება"}
                      </div>
                    </TableCell>
                    <TableCell className="text-sm">
                      {t.assigned_agent_id ? agentName.get(t.assigned_agent_id) : "—"}
                    </TableCell>
                    <TableCell>
                      <StatusBadge status={t.status} />
                    </TableCell>
                    <TableCell className="text-xs">{t.priority}</TableCell>
                    <TableCell>
                      <ModelBadge model={t.model_chosen ?? t.model_override} reason={t.model_reason} />
                    </TableCell>
                    <TableCell className="text-right">
                      {RUNNABLE.has(t.status) && !(t.status === "backlog" && t.scheduled) && (
                        <Button
                          size="xs"
                          variant="outline"
                          disabled={act.isPending}
                          onClick={() => act.mutate({ t, action: "run" })}
                        >
                          <Play /> გაშვება
                        </Button>
                      )}
                      {(ACTIVE.has(t.status) || t.status === "ready") && (
                        <Button
                          size="xs"
                          variant="ghost"
                          disabled={act.isPending}
                          onClick={() => act.mutate({ t, action: "cancel" })}
                        >
                          <Ban /> გაუქმება
                        </Button>
                      )}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </CardContent>
        </Card>
      )}

      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="sm:max-w-2xl">
          <DialogHeader>
            <DialogTitle>ახალი ტასკი</DialogTitle>
            <DialogDescription>
              The agent works in a new git worktree on branch task/&lt;id&gt;. Main is never touched.
            </DialogDescription>
          </DialogHeader>
          <TaskForm
            defaultProjectId={project === ALL ? undefined : Number(project)}
            pending={create.isPending}
            onSubmit={(body) => create.mutate(body)}
            onCancel={() => setOpen(false)}
          />
        </DialogContent>
      </Dialog>
    </>
  );
}
