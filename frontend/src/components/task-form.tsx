"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { api, MODELS, type TaskCreate } from "@/lib/api";

const NONE = "__none__";

type Props = {
  defaultProjectId?: number;
  pending: boolean;
  onSubmit: (body: TaskCreate) => void;
  onCancel: () => void;
};

export function TaskForm({ defaultProjectId, pending, onSubmit, onCancel }: Props) {
  const projects = useQuery({ queryKey: ["projects"], queryFn: api.projects.list });
  const agents = useQuery({ queryKey: ["agents"], queryFn: api.agents.list });
  const [projectId, setProjectId] = useState<string>(defaultProjectId ? String(defaultProjectId) : "");
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [criteria, setCriteria] = useState("");
  const [agentId, setAgentId] = useState<string>("");
  const [priority, setPriority] = useState("3");
  const [model, setModel] = useState<string>(NONE);
  const [deps, setDeps] = useState<number[]>([]);
  const [runNow, setRunNow] = useState(true);

  const pid = Number(projectId) || undefined;
  const projectTasks = useQuery({
    queryKey: ["tasks", { project_id: pid }],
    queryFn: () => api.tasks.list({ project_id: pid }),
    enabled: !!pid,
  });
  const enabledAgents = (agents.data ?? []).filter((a) => a.enabled);
  const agent = enabledAgents.find((a) => String(a.id) === agentId);
  const candidates = (projectTasks.data ?? []).filter((t) => t.status !== "cancelled");

  return (
    <form
      className="space-y-4"
      onSubmit={(e) => {
        e.preventDefault();
        if (!pid) return;
        onSubmit({
          project_id: pid,
          title: title.trim(),
          description,
          acceptance_criteria: criteria.split("\n").map((s) => s.trim()).filter(Boolean),
          assigned_agent_id: agentId ? Number(agentId) : null,
          priority: Number(priority),
          model_override: model === NONE ? null : model,
          depends_on: deps,
          run: runNow,
          allow_duplicate: false,
        });
      }}
    >
      <div className="grid gap-4 sm:grid-cols-2">
        <div className="space-y-1.5">
          <Label>პროექტი</Label>
          <Select value={projectId} onValueChange={(v) => { if (v) { setProjectId(v); setDeps([]); } }}>
            <SelectTrigger className="w-full">
              <SelectValue placeholder="აირჩიე პროექტი" />
            </SelectTrigger>
            <SelectContent>
              {projects.data?.map((p) => (
                <SelectItem key={p.id} value={String(p.id)}>
                  {p.name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <div className="space-y-1.5">
          <Label>აგენტი</Label>
          <Select value={agentId} onValueChange={(v) => v && setAgentId(v)}>
            <SelectTrigger className="w-full">
              <SelectValue placeholder="აირჩიე აგენტი" />
            </SelectTrigger>
            <SelectContent>
              {enabledAgents.map((a) => (
                <SelectItem key={a.id} value={String(a.id)}>
                  {a.name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <div className="space-y-1.5 sm:col-span-2">
          <Label htmlFor="title">სათაური</Label>
          <Input id="title" required maxLength={300} value={title} onChange={(e) => setTitle(e.target.value)} />
        </div>
        <div className="space-y-1.5 sm:col-span-2">
          <Label htmlFor="desc">აღწერა</Label>
          <Textarea id="desc" rows={3} value={description} onChange={(e) => setDescription(e.target.value)} />
        </div>
        <div className="space-y-1.5 sm:col-span-2">
          <Label htmlFor="criteria">რა უნდა შესრულდეს</Label>
          <Textarea
            id="criteria"
            rows={3}
            placeholder="თითო ხაზზე ერთი"
            value={criteria}
            onChange={(e) => setCriteria(e.target.value)}
          />
        </div>
        <div className="space-y-1.5">
          <Label>პრიორიტეტი</Label>
          <Select value={priority} onValueChange={(v) => v && setPriority(v)}>
            <SelectTrigger className="w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {["1", "2", "3", "4", "5"].map((p) => (
                <SelectItem key={p} value={p}>
                  {p}
                  {p === "1" ? " (highest)" : p === "5" ? " (lowest)" : ""}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <div className="space-y-1.5">
          <Label>მოდელი</Label>
          <Select value={model} onValueChange={(v) => v && setModel(v)}>
            <SelectTrigger className="w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={NONE}>
                Agent default{agent ? ` (${agent.default_model})` : ""}
              </SelectItem>
              {MODELS.filter((m) => !agent || agent.allowed_models.includes(m)).map((m) => (
                <SelectItem key={m} value={m}>
                  {m}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        {candidates.length > 0 && (
          <div className="space-y-2 sm:col-span-2">
            <Label>რომელ ტასკს ელოდოს</Label>
            <div className="grid max-h-36 gap-1.5 overflow-y-auto sm:grid-cols-2">
              {candidates.map((t) => (
                <label key={t.id} className="flex items-center gap-2 text-sm">
                  <Checkbox
                    checked={deps.includes(t.id)}
                    onCheckedChange={(on) =>
                      setDeps((d) => (on === true ? [...d, t.id] : d.filter((x) => x !== t.id)))
                    }
                  />
                  <span className="truncate">
                    #{t.id} {t.title}
                  </span>
                </label>
              ))}
            </div>
          </div>
        )}
        <label className="flex items-center gap-2 text-sm sm:col-span-2">
          <Checkbox checked={runNow} onCheckedChange={(on) => setRunNow(on === true)} />
          გაეშვას, როგორც კი წინა ტასკები დასრულდება
        </label>
      </div>
      <div className="flex justify-end gap-2">
        <Button type="button" variant="outline" onClick={onCancel}>
          გაუქმება
        </Button>
        <Button type="submit" disabled={pending || !pid || !title.trim()}>
          {pending ? "იქმნება…" : "ტასკის შექმნა"}
        </Button>
      </div>
    </form>
  );
}
