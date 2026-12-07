"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, RotateCcw, Trash2 } from "lucide-react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { Suspense, useState } from "react";
import { toast } from "sonner";

import { ErrorBox, LoadingRows, PageHeader } from "@/components/page";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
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
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { type Agent, type AgentCreate, api, MODELS } from "@/lib/api";
import { splitList } from "@/lib/format";

type FormState = {
  key: string;
  name: string;
  role: string;
  system_prompt: string;
  default_model: string;
  allowed_models: string[];
  allowed_tools: string;
  mcp_servers: string;
  enabled: boolean;
  can_delegate_to: string[];
  max_turns: string;
  max_tool_calls: string;
  max_output_tokens: string;
  timeout_s: string;
  max_cost_per_task_usd: string;
};

const LIMITS: { key: keyof FormState; label: string; hint: string }[] = [
  { key: "max_turns", label: "ნაბიჯების ლიმიტი", hint: "ერთ გაშვებაზე" },
  { key: "max_tool_calls", label: "ბრძანებების ლიმიტი", hint: "ერთ გაშვებაზე" },
  { key: "max_output_tokens", label: "პასუხის ტოკენების ლიმიტი", hint: "ერთ გაშვებაზე" },
  { key: "timeout_s", label: "დროის ლიმიტი (წმ)", hint: "ერთ გაშვებაზე" },
  { key: "max_cost_per_task_usd", label: "ფასის ლიმიტი ტასკზე ($)", hint: "ცარიელი = შეუზღუდავი" },
];

function toForm(a?: Agent): FormState {
  return {
    key: a?.key ?? "",
    name: a?.name ?? "",
    role: a?.role ?? "",
    system_prompt: a?.system_prompt ?? "",
    default_model: a?.default_model ?? "claude-sonnet-5-5",
    allowed_models: a?.allowed_models ?? [...MODELS],
    allowed_tools: (a?.allowed_tools ?? ["Read", "Glob", "Grep"]).join(", "),
    mcp_servers: (a?.mcp_servers ?? []).join(", "),
    enabled: a?.enabled ?? true,
    can_delegate_to: a?.can_delegate_to ?? [],
    max_turns: String(a?.max_turns ?? 20),
    max_tool_calls: String(a?.max_tool_calls ?? 60),
    max_output_tokens: String(a?.max_output_tokens ?? 4000),
    timeout_s: String(a?.timeout_s ?? 900),
    max_cost_per_task_usd: a?.max_cost_per_task_usd != null ? String(a.max_cost_per_task_usd) : "",
  };
}

function toPayload(f: FormState): AgentCreate {
  return {
    key: f.key.trim(),
    name: f.name.trim(),
    role: f.role,
    system_prompt: f.system_prompt,
    default_model: f.default_model,
    allowed_models: f.allowed_models,
    allowed_tools: splitList(f.allowed_tools),
    mcp_servers: splitList(f.mcp_servers),
    enabled: f.enabled,
    can_delegate_to: f.can_delegate_to,
    max_turns: Number(f.max_turns),
    max_tool_calls: Number(f.max_tool_calls),
    max_output_tokens: Number(f.max_output_tokens),
    timeout_s: Number(f.timeout_s),
    max_cost_per_task_usd: f.max_cost_per_task_usd.trim() ? f.max_cost_per_task_usd.trim() : null,
  };
}

function toggle(list: string[], value: string, on: boolean): string[] {
  return on ? [...new Set([...list, value])] : list.filter((x) => x !== value);
}

function AgentEditor({ agent, all }: { agent?: Agent; all: Agent[] }) {
  const isNew = !agent;
  const router = useRouter();
  const qc = useQueryClient();
  const [f, setF] = useState<FormState>(() => toForm(agent));
  const [confirmDelete, setConfirmDelete] = useState(false);
  const set = <K extends keyof FormState>(k: K, v: FormState[K]) => setF((s) => ({ ...s, [k]: v }));

  const done = (a: Agent, msg: string) => {
    qc.invalidateQueries({ queryKey: ["agents"] });
    qc.setQueryData(["agents", a.id], a);
    toast.success(msg);
  };
  const save = useMutation({
    mutationFn: () => {
      const body = toPayload(f);
      if (isNew) return api.agents.create(body);
      const { key: _key, ...update } = body;
      void _key;
      return api.agents.update(agent.id, update);
    },
    onSuccess: (a) => {
      done(a, isNew ? `აგენტი „${a.name}“ შეიქმნა` : "შენახულია");
      if (isNew) router.push(`/agents/${a.id}`);
      else setF(toForm(a));
    },
    onError: (e) => toast.error(e.message),
  });
  const reset = useMutation({
    mutationFn: () => api.agents.resetPrompt(agent!.id),
    onSuccess: (a) => {
      done(a, "ინსტრუქცია საწყისზე დაბრუნდა");
      setF(toForm(a));
    },
    onError: (e) => toast.error(e.message),
  });
  const remove = useMutation({
    mutationFn: () => api.agents.remove(agent!.id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["agents"] });
      toast.success("აგენტი წაიშალა");
      router.push("/agents");
    },
    onError: (e) => toast.error(e.message),
  });

  const others = all.filter((a) => a.key !== f.key);

  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        save.mutate();
      }}
      className="space-y-4"
    >
      <PageHeader
        title={isNew ? "ახალი აგენტი" : agent.name}
        description={isNew ? "შენი შექმნილი აგენტი იშლება; საწყისი აგენტი მხოლოდ ითიშება." : agent.role}
        actions={
          <>
            {!isNew && agent.is_seed && (
              <Button type="button" variant="outline" disabled={reset.isPending} onClick={() => reset.mutate()}>
                <RotateCcw className="size-4" /> ინსტრუქციის აღდგენა
              </Button>
            )}
            {!isNew && !agent.is_seed && (
              <Button
                type="button"
                variant="destructive"
                disabled={remove.isPending}
                onClick={() => (confirmDelete ? remove.mutate() : setConfirmDelete(true))}
              >
                <Trash2 className="size-4" /> {confirmDelete ? "დასადასტურებლად დააჭირე" : "წაშლა"}
              </Button>
            )}
            <Button type="submit" disabled={save.isPending}>
              {save.isPending ? "ინახება…" : isNew ? "აგენტის შექმნა" : "შენახვა"}
            </Button>
          </>
        }
      />

      <Card>
        <CardHeader>
          <CardTitle>ვინაობა</CardTitle>
        </CardHeader>
        <CardContent className="grid gap-4 sm:grid-cols-2">
          <div className="space-y-1.5">
            <Label htmlFor="name">სახელი</Label>
            <Input id="name" required value={f.name} onChange={(e) => set("name", e.target.value)} />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="key">კოდი</Label>
            <Input
              id="key"
              required
              disabled={!isNew}
              placeholder="e.g. mobile_dev"
              className="font-mono"
              value={f.key}
              onChange={(e) => set("key", e.target.value)}
            />
          </div>
          <div className="space-y-1.5 sm:col-span-2">
            <Label htmlFor="role">როლი</Label>
            <Input id="role" value={f.role} onChange={(e) => set("role", e.target.value)} />
          </div>
          <div className="flex items-center gap-2">
            <Switch id="enabled" checked={f.enabled} onCheckedChange={(v) => set("enabled", v)} />
            <Label htmlFor="enabled">ჩართულია</Label>
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>ინსტრუქცია</CardTitle>
        </CardHeader>
        <CardContent className="space-y-1.5">
          <Textarea
            rows={9}
            className="font-mono text-xs"
            value={f.system_prompt}
            onChange={(e) => set("system_prompt", e.target.value)}
          />
          <p className="text-xs text-muted-foreground">
            {f.system_prompt.length} სიმბოლო (~{Math.ceil(f.system_prompt.length / 4)} ტოკენი). იყოს მოკლე
            და უცვლელი: ყოველ გაშვებას ახლავს და ქეშიდან იკითხება.
          </p>
        </CardContent>
      </Card>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>მოდელები</CardTitle>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="space-y-1.5">
              <Label>ძირითადი მოდელი</Label>
              <Select value={f.default_model} onValueChange={(v) => v && set("default_model", v)}>
                <SelectTrigger className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {f.allowed_models.map((m) => (
                    <SelectItem key={m} value={m}>
                      {m}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <p className="text-xs text-muted-foreground">The model router picks per task; this is the fallback.</p>
            </div>
            <div className="space-y-2">
              <Label>ნებადართული მოდელები</Label>
              {MODELS.map((m) => (
                <label key={m} className="flex items-center gap-2 text-sm">
                  <Checkbox
                    checked={f.allowed_models.includes(m)}
                    onCheckedChange={(on) => set("allowed_models", toggle(f.allowed_models, m, on === true))}
                  />
                  <span className="font-mono text-xs">{m}</span>
                </label>
              ))}
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>ლიმიტები</CardTitle>
          </CardHeader>
          <CardContent className="grid grid-cols-2 gap-3">
            {LIMITS.map(({ key, label, hint }) => (
              <div key={key} className="space-y-1">
                <Label htmlFor={key} className="text-xs">
                  {label}
                </Label>
                <Input
                  id={key}
                  type="number"
                  min={0}
                  step={key === "max_cost_per_task_usd" ? "0.01" : "1"}
                  placeholder={hint}
                  value={f[key] as string}
                  onChange={(e) => set(key, e.target.value)}
                />
              </div>
            ))}
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>ხელსაწყოები</CardTitle>
          </CardHeader>
          <CardContent className="space-y-3">
            <div className="space-y-1.5">
              <Label htmlFor="tools">ნებადართული ხელსაწყოები</Label>
              <Input
                id="tools"
                className="font-mono text-xs"
                value={f.allowed_tools}
                onChange={(e) => set("allowed_tools", e.target.value)}
              />
              <p className="text-xs text-muted-foreground">Claude Code-ის ხელსაწყოების სახელები, მძიმით გამოყოფილი.</p>
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="mcp">MCP სერვერები</Label>
              <Input
                id="mcp"
                className="font-mono text-xs"
                placeholder="(არ არის დამატებული)"
                value={f.mcp_servers}
                onChange={(e) => set("mcp_servers", e.target.value)}
              />
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>ვის შეუძლია გადასცეს საქმე</CardTitle>
          </CardHeader>
          <CardContent className="grid grid-cols-2 gap-2">
            {others.map((a) => (
              <label key={a.key} className="flex items-center gap-2 text-sm">
                <Checkbox
                  checked={f.can_delegate_to.includes(a.key)}
                  onCheckedChange={(on) => set("can_delegate_to", toggle(f.can_delegate_to, a.key, on === true))}
                />
                <span className={a.enabled ? "" : "text-muted-foreground"}>{a.name}</span>
              </label>
            ))}
          </CardContent>
        </Card>
      </div>
    </form>
  );
}

function AgentPageInner() {
  const param = useParams<{ id: string }>().id;
  const isNew = param === "new";
  const id = Number(param);
  const all = useQuery({ queryKey: ["agents"], queryFn: api.agents.list });
  const agent = useQuery({
    queryKey: ["agents", id],
    queryFn: () => api.agents.get(id),
    enabled: !isNew,
  });

  const loading = all.isPending || (!isNew && agent.isPending);
  const error = all.error ?? (isNew ? null : agent.error);

  return (
    <>
      <Link href="/agents" className="mb-3 inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground">
        <ArrowLeft className="size-4" /> აგენტები
      </Link>
      {error ? (
        <ErrorBox error={error} />
      ) : loading ? (
        <LoadingRows rows={5} />
      ) : (
        <AgentEditor key={agent.data?.updated_at ?? "new"} agent={isNew ? undefined : agent.data} all={all.data ?? []} />
      )}
    </>
  );
}

// useParams() is request-time data; with cacheComponents it must sit under Suspense.
export default function AgentPage() {
  return (
    <Suspense fallback={<LoadingRows rows={4} />}>
      <AgentPageInner />
    </Suspense>
  );
}
