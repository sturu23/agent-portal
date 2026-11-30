"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import type { Project, ProjectCreate } from "@/lib/api";

export type ProjectFormValues = {
  name: string;
  repo_path: string;
  default_branch: string;
  description: string;
  goals: string;
  daily_token_budget: string;
};

export function toFormValues(p?: Project): ProjectFormValues {
  return {
    name: p?.name ?? "",
    repo_path: p?.repo_path ?? "",
    default_branch: p?.default_branch ?? "",
    description: p?.description ?? "",
    goals: p?.goals ?? "",
    daily_token_budget: p?.daily_token_budget != null ? String(p.daily_token_budget) : "",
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
  };
}

export function ProjectForm({
  initial,
  submitLabel,
  pending,
  onSubmit,
  onCancel,
}: {
  initial: ProjectFormValues;
  submitLabel: string;
  pending: boolean;
  onSubmit: (values: ProjectFormValues) => void;
  onCancel?: () => void;
}) {
  const [v, setV] = useState(initial);
  const set = (k: keyof ProjectFormValues) => (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) =>
    setV({ ...v, [k]: e.target.value });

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
          <Label htmlFor="name">Name</Label>
          <Input id="name" required value={v.name} onChange={set("name")} />
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="default_branch">Main branch</Label>
          <Input
            id="default_branch"
            placeholder="detected from repo"
            value={v.default_branch}
            onChange={set("default_branch")}
          />
        </div>
      </div>
      <div className="space-y-1.5">
        <Label htmlFor="repo_path">Repository path</Label>
        <Input
          id="repo_path"
          required
          placeholder="E:\Repos\my-startup"
          className="font-mono"
          value={v.repo_path}
          onChange={set("repo_path")}
        />
        <p className="text-xs text-muted-foreground">
          Absolute path to the root of an existing git repository on this machine.
        </p>
      </div>
      <div className="space-y-1.5">
        <Label htmlFor="description">Description</Label>
        <Textarea id="description" rows={2} value={v.description} onChange={set("description")} />
      </div>
      <div className="space-y-1.5">
        <Label htmlFor="goals">Goals</Label>
        <Textarea id="goals" rows={4} value={v.goals} onChange={set("goals")} />
      </div>
      <div className="space-y-1.5 sm:w-1/2">
        <Label htmlFor="budget">Daily token budget</Label>
        <Input
          id="budget"
          type="number"
          min={0}
          placeholder="global default"
          value={v.daily_token_budget}
          onChange={set("daily_token_budget")}
        />
      </div>
      <div className="flex justify-end gap-2 pt-2">
        {onCancel && (
          <Button type="button" variant="outline" onClick={onCancel}>
            Cancel
          </Button>
        )}
        <Button type="submit" disabled={pending}>
          {pending ? "Saving…" : submitLabel}
        </Button>
      </div>
    </form>
  );
}
