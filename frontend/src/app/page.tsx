"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";

import { ComingSoon, PageHeader } from "@/components/page";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { UsageCard } from "@/components/usage";
import { api } from "@/lib/api";
import { formatTokens } from "@/lib/format";

function Stat({ label, value, href }: { label: string; value: React.ReactNode; href?: string }) {
  const body = (
    <Card className={href ? "transition-colors hover:bg-accent/40" : ""}>
      <CardHeader>
        <CardTitle className="text-xs font-normal text-muted-foreground">{label}</CardTitle>
      </CardHeader>
      <CardContent className="text-2xl font-semibold tracking-tight">{value}</CardContent>
    </Card>
  );
  return href ? <Link href={href}>{body}</Link> : body;
}

export default function OverviewPage() {
  const health = useQuery({ queryKey: ["health"], queryFn: api.health, refetchInterval: 15_000 });
  const projects = useQuery({ queryKey: ["projects"], queryFn: api.projects.list });
  const agents = useQuery({ queryKey: ["agents"], queryFn: api.agents.list });
  const budgets = useQuery({ queryKey: ["budgets"], queryFn: api.settings.budgets });

  const services = health.data
    ? Object.entries(health.data).map(([k, v]) => `${k}: ${v}`).join(" · ")
    : health.isError
      ? "API not reachable"
      : "checking…";

  return (
    <>
      <PageHeader title="Overview" description={services} />
      <div className="mb-6 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <Stat label="Projects" value={projects.data?.length ?? "—"} href="/projects" />
        <Stat
          label="Agents enabled"
          value={agents.data ? `${agents.data.filter((a) => a.enabled).length} / ${agents.data.length}` : "—"}
          href="/agents"
        />
        <Stat label="Pending approvals" value="0" href="/approvals" />
        <Stat label="Daily token budget" value={budgets.data ? formatTokens(budgets.data.daily_token_budget) : "—"} />
      </div>
      <UsageCard />
      <ComingSoon
        phase={5}
        what="Project health, agents working right now, pending approvals and today's tokens and cost."
      />
    </>
  );
}
