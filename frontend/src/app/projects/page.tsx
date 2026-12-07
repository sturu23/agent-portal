"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FolderGit2, Plus } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";

import { AutopilotBadge } from "@/components/autopilot";
import { ErrorBox, LoadingRows, PageHeader } from "@/components/page";
import { ProjectForm, toFormValues, toPayload } from "@/components/project-form";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { ka } from "@/lib/labels";
import { api } from "@/lib/api";
import { formatTokens } from "@/lib/format";

export default function ProjectsPage() {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const projects = useQuery({ queryKey: ["projects"], queryFn: api.projects.list });
  const create = useMutation({
    mutationFn: api.projects.create,
    onSuccess: (p) => {
      qc.invalidateQueries({ queryKey: ["projects"] });
      toast.success(`პროექტი „${p.name}“ შეიქმნა`);
      setOpen(false);
    },
    onError: (e) => toast.error(e.message),
  });

  return (
    <>
      <PageHeader
        title="პროექტები"
        description="თითო პროექტი ამ კომპიუტერის ერთი git საქაღალდეა."
        actions={
          <Button onClick={() => setOpen(true)}>
            <Plus className="size-4" /> ახალი პროექტი
          </Button>
        }
      />

      {projects.isPending && <LoadingRows />}
      {projects.isError && <ErrorBox error={projects.error} />}
      {projects.data?.length === 0 && (
        <div className="rounded-lg border border-dashed py-12 text-center text-sm text-muted-foreground">
          პროექტები ჯერ არ არის. შექმენი, რომ გუნდს სამუშაო ჰქონდეს.
        </div>
      )}

      <div className="grid gap-3">
        {projects.data?.map((p) => (
          <Link key={p.id} href={`/projects/${p.id}`}>
            <Card className="transition-colors hover:bg-accent/40">
              <CardContent className="flex items-center gap-4">
                <FolderGit2 className="size-5 shrink-0 text-muted-foreground" />
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2">
                    <span className="font-medium">{p.name}</span>
                    <Badge variant={p.status === "active" ? "secondary" : "outline"}>{ka(p.status)}</Badge>
                    <AutopilotBadge on={p.autopilot} />
                  </div>
                  <div className="truncate font-mono text-xs text-muted-foreground">
                    {p.repo_path} · {p.default_branch}
                  </div>
                </div>
                <div className="text-right text-xs text-muted-foreground">
                  <div>ჯანმრთელობა {p.health_score ?? "—"}</div>
                  <div>
                    Budget{" "}
                    {p.daily_token_budget != null ? formatTokens(p.daily_token_budget) : "საერთო"}
                  </div>
                </div>
              </CardContent>
            </Card>
          </Link>
        ))}
      </div>

      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="sm:max-w-2xl">
          <DialogHeader>
            <DialogTitle>ახალი პროექტი</DialogTitle>
            <DialogDescription>შექმენი ახალი git საქაღალდე ან მიუთითე არსებული.</DialogDescription>
          </DialogHeader>
          <ProjectForm
            isNew
            initial={toFormValues()}
            submitLabel="პროექტის შექმნა"
            pending={create.isPending}
            onSubmit={(v) => create.mutate(toPayload(v))}
            onCancel={() => setOpen(false)}
          />
        </DialogContent>
      </Dialog>
    </>
  );
}
