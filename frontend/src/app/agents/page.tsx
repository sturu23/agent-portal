"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowRight, Plus } from "lucide-react";
import Link from "next/link";
import { toast } from "sonner";

import { ErrorBox, LoadingRows, PageHeader } from "@/components/page";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Switch } from "@/components/ui/switch";
import { type Agent, api } from "@/lib/api";
import { shortModel } from "@/lib/format";

function AgentCard({ agent, names }: { agent: Agent; names: Map<string, string> }) {
  const qc = useQueryClient();
  const toggle = useMutation({
    mutationFn: (enabled: boolean) => api.agents.update(agent.id, { enabled }),
    onSuccess: (a) => {
      qc.setQueryData<Agent[]>(["agents"], (old) => old?.map((x) => (x.id === a.id ? a : x)));
      toast.success(`${a.name}: ${a.enabled ? "ჩაირთო" : "გამოირთო"}`);
    },
    onError: (e) => toast.error(e.message),
  });

  return (
    <Card className={agent.enabled ? "" : "opacity-60"}>
      <CardHeader className="flex flex-row items-start justify-between gap-2">
        <div className="min-w-0">
          <CardTitle className="truncate text-sm">
            <Link href={`/agents/${agent.id}`} className="hover:underline">
              {agent.name}
            </Link>
          </CardTitle>
          <p className="mt-1 line-clamp-2 text-xs text-muted-foreground">{agent.role}</p>
        </div>
        <Switch
          checked={agent.enabled}
          disabled={toggle.isPending}
          onCheckedChange={(v) => toggle.mutate(v)}
          aria-label={`${agent.name}-ის ჩართვა`}
        />
      </CardHeader>
      <CardContent className="space-y-3 text-xs">
        <div className="flex flex-wrap items-center gap-1.5">
          <Badge variant="secondary">{shortModel(agent.default_model)}</Badge>
          <Badge variant="outline">თავისუფალია</Badge>
          {!agent.is_seed && <Badge variant="outline">ჩემი</Badge>}
          {agent.prompt_customized && agent.is_seed && <Badge variant="outline">შეცვლილი ინსტრუქცია</Badge>}
        </div>
        {agent.can_delegate_to.length > 0 && (
          <div className="flex items-start gap-1.5 text-muted-foreground">
            <ArrowRight className="mt-0.5 size-3 shrink-0" />
            <span>{agent.can_delegate_to.map((k) => names.get(k) ?? k).join(", ")}</span>
          </div>
        )}
        <div className="grid grid-cols-3 gap-2 border-t pt-2 text-muted-foreground">
          <div>
            <div className="text-foreground">—</div>წარმატება
          </div>
          <div>
            <div className="text-foreground">—</div>შემოწმებები
          </div>
          <div>
            <div className="text-foreground">—</div>ტოკენი/ტასკი
          </div>
        </div>
      </CardContent>
    </Card>
  );
}

export default function AgentsPage() {
  const agents = useQuery({ queryKey: ["agents"], queryFn: api.agents.list });
  const names = new Map((agents.data ?? []).map((a) => [a.key, a.name]));
  const enabled = agents.data?.filter((a) => a.enabled).length ?? 0;

  return (
    <>
      <PageHeader
        title="აგენტები"
        description={
          agents.data
            ? `ჩართულია ${enabled} / ${agents.data.length}. სტატისტიკა „ანალიტიკაშია“.`
            : undefined
        }
        actions={
          <Button nativeButton={false} render={<Link href="/agents/new" />}>
            <Plus className="size-4" /> ახალი აგენტი
          </Button>
        }
      />
      {agents.isPending && <LoadingRows rows={4} />}
      {agents.isError && <ErrorBox error={agents.error} />}
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {agents.data?.map((a) => <AgentCard key={a.id} agent={a} names={names} />)}
      </div>
    </>
  );
}
