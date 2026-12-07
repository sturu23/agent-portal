"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { api, type Project, type ProjectCreate } from "@/lib/api";
import { cn } from "@/lib/utils";

export type ProjectFormValues = {
  name: string;
  repo_path: string;
  default_branch: string;
  description: string;
  goals: string;
  daily_token_budget: string;
  create_repo: boolean;
};

/** Same rule as the backend's slugify (folder name suggestion only). */
function slugify(text: string): string {
  return text.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 100) || "project";
}

function joinPath(root: string, name: string): string {
  const sep = root.includes("/") && !root.includes("\\") ? "/" : "\\";
  return root.replace(/[\\/]+$/, "") + sep + name;
}

export function toFormValues(p?: Project): ProjectFormValues {
  return {
    name: p?.name ?? "",
    repo_path: p?.repo_path ?? "",
    default_branch: p?.default_branch ?? "",
    description: p?.description ?? "",
    goals: p?.goals ?? "",
    daily_token_budget: p?.daily_token_budget != null ? String(p.daily_token_budget) : "",
    create_repo: !p, // new projects: create the repo by default
  };
}

export function toPayload(v: ProjectFormValues): ProjectCreate {
  return {
    name: v.name.trim(),
    repo_path: v.repo_path.trim(),
    default_branch: v.default_branch.trim() || null,
    description: v.description,
    goals: v.goals,
    daily_token_budget: v.daily_token_budget.trim() ? Number(v.daily_token_budget) : null,
    create_repo: v.create_repo,
  };
}

export function ProjectForm({
  initial,
  submitLabel,
  pending,
  onSubmit,
  onCancel,
  isNew = false,
}: {
  isNew?: boolean;
  initial: ProjectFormValues;
  submitLabel: string;
  pending: boolean;
  onSubmit: (values: ProjectFormValues) => void;
  onCancel?: () => void;
}) {
  const [v, setV] = useState(initial);
  // The path follows the name (<PROJECTS_ROOT>\<slug>) until it is edited by hand.
  const [pathEdited, setPathEdited] = useState(!isNew);
  const defaults = useQuery({
    queryKey: ["projects", "defaults"],
    queryFn: api.projects.defaults,
    enabled: isNew,
    staleTime: Infinity,
  });
  const root = defaults.data?.projects_root;
  const suggested = (name: string) => (root && name.trim() ? joinPath(root, slugify(name)) : "");
  const set = (k: keyof ProjectFormValues) => (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => {
    const next = { ...v, [k]: e.target.value };
    if (k === "name" && !pathEdited && next.create_repo) next.repo_path = suggested(e.target.value);
    if (k === "repo_path") setPathEdited(true);
    setV(next);
  };
  const setMode = (create: boolean) =>
    setV({
      ...v,
      create_repo: create,
      repo_path: !pathEdited ? (create ? suggested(v.name) : "") : v.repo_path,
    });

  return (
    <form
      className="space-y-4"
      onSubmit={(e) => {
        e.preventDefault();
        onSubmit(v);
      }}
    >
      <div className="grid gap-4 sm:grid-cols-2">
        <div className="space-y-1.5">
          <Label htmlFor="name">სახელი</Label>
          <Input id="name" required value={v.name} onChange={set("name")} />
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="default_branch">მთავარი ბრენჩი</Label>
          <Input
            id="default_branch"
            placeholder="თავისით დგინდება"
            value={v.default_branch}
            onChange={set("default_branch")}
          />
        </div>
      </div>
      {isNew && (
        <div className="space-y-1.5">
          <Label>საქაღალდე (git)</Label>
          <div className="inline-flex rounded-md border p-0.5 text-sm" role="radiogroup">
            {[
              { create: true, label: "ახლის შექმნა" },
              { create: false, label: "არსებულის გამოყენება" },
            ].map((o) => (
              <button
                key={o.label}
                type="button"
                role="radio"
                aria-checked={v.create_repo === o.create}
                onClick={() => setMode(o.create)}
                className={cn(
                  "rounded px-3 py-1 transition-colors",
                  v.create_repo === o.create ? "bg-accent font-medium" : "text-muted-foreground hover:text-foreground",
                )}
              >
                {o.label}
              </button>
            ))}
          </div>
        </div>
      )}
      <div className="space-y-1.5">
        <Label htmlFor="repo_path">{v.create_repo ? "ახალი პროექტის საქაღალდე" : "არსებული საქაღალდის მისამართი"}</Label>
        <Input
          id="repo_path"
          required
          placeholder="E:\Repos\my-startup"
          className="font-mono"
          value={v.repo_path}
          onChange={set("repo_path")}
        />
        <p className="text-xs text-muted-foreground">
          {v.create_repo
            ? "თუ არ არსებობს, შეიქმნება (git init, README.md, .gitignore, პირველი commit). არსებული git საქაღალდე უცვლელად გამოიყენება."
            : "ამ კომპიუტერზე არსებული git საქაღალდის სრული მისამართი."}
        </p>
      </div>
      <div className="space-y-1.5">
        <Label htmlFor="description">აღწერა</Label>
        <Textarea id="description" rows={2} value={v.description} onChange={set("description")} />
      </div>
      <div className="space-y-1.5">
        <Label htmlFor="goals">პროექტის მიზნები</Label>
        <Textarea id="goals" rows={4} value={v.goals} onChange={set("goals")} />
      </div>
      <div className="space-y-1.5 sm:w-1/2">
        <Label htmlFor="budget">დღიური ტოკენების ლიმიტი</Label>
        <Input
          id="budget"
          type="number"
          min={0}
          placeholder="საერთო"
          value={v.daily_token_budget}
          onChange={set("daily_token_budget")}
        />
      </div>
      <div className="flex justify-end gap-2 pt-2">
        {onCancel && (
          <Button type="button" variant="outline" onClick={onCancel}>
            გაუქმება
          </Button>
        )}
        <Button type="submit" disabled={pending}>
          {pending ? "ინახება…" : submitLabel}
        </Button>
      </div>
    </form>
  );
}
