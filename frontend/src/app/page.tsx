"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";

import { PageHeader } from "@/components/page";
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
  const overview = useQuery({
    queryKey: ["analytics", "overview"],
    queryFn: api.analytics.overview,
    refetchInterval: 15_000,
  });
  const budgets = useQuery({ queryKey: ["budgets"], queryFn: api.settings.budgets });

  const services = health.data
    ? Object.entries(health.data).map(([k, v]) => `${k}: ${v}`).join(" · ")
    : health.isError
      ? "სერვერთან კავშირი არ არის"
      : "checking…";

  return (
    <>
      <PageHeader title="მთავარი" description={services} />
      <div className="mb-6 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <Stat label="პროექტები" value={projects.data?.length ?? "—"} href="/projects" />
        <Stat
          label="ჩართული აგენტები"
          value={agents.data ? `${agents.data.filter((a) => a.enabled).length} / ${agents.data.length}` : "—"}
          href="/agents"
        />
        <Stat label="ელის შენს დასტურს" value={overview.data?.pending_approvals ?? "—"} href="/approvals" />
        <Stat label="დღეს დახარჯული ტოკენი" value={overview.data ? formatTokens(overview.data.tokens_today) : "—"} href="/analytics" />
        <Stat label="დღიური ლიმიტი" value={budgets.data ? formatTokens(budgets.data.daily_token_budget) : "—"} />
      </div>
      <UsageCard />
      <h2 className="mt-8 mb-3 text-lg font-semibold">ბოლო 24 საათი</h2>
      <div className="grid gap-6 lg:grid-cols-2">
        {overview.data?.projects.map((p) => (
          <Card key={p.id}>
            <CardHeader>
              <CardTitle className="flex justify-between gap-2">
                <Link href={`/projects/${p.id}`} className="hover:underline">
                  {p.name}
                </Link>
                <span className={p.health >= 80 ? "text-emerald-400" : p.health >= 50 ? "text-amber-400" : "text-red-400"}>
                  ჯანმრთელობა {p.health}/100
                </span>
              </CardTitle>
              <p className="text-xs text-muted-foreground">
                {p.done}/{p.total} ტასკი შესრულდა · დღეს {formatTokens(p.tokens_today)} ტოკენი
              </p>
            </CardHeader>
            <CardContent className="space-y-2 text-sm">
              {(
                [
                  ["დასრულდა", p.standup.finished],
                  ["ახლა კეთდება", p.standup.working],
                  ["გაჭედილია", p.standup.blocked],
                  ["შემდეგი", p.standup.next],
                ] as const
              )
                .filter(([, items]) => items.length > 0)
                .map(([label, items]) => (
                  <div key={label}>
                    <p className="text-xs text-muted-foreground">{label}</p>
                    {items.slice(0, 5).map((t, i) => (
                      <p key={i}>{t}</p>
                    ))}
                  </div>
                ))}
              {Object.values(p.standup).every((x) => x.length === 0) && (
                <p className="text-muted-foreground">ბოლო დღეს არაფერი მომხდარა.</p>
              )}
            </CardContent>
          </Card>
        ))}
      </div>
    </>
  );
}
