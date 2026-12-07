"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";

import { ErrorBox, LoadingRows, PageHeader } from "@/components/page";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { api } from "@/lib/api";
import { formatTokens, shortModel } from "@/lib/format";

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>{title}</CardTitle>
      </CardHeader>
      <CardContent className="overflow-x-auto text-sm">{children}</CardContent>
    </Card>
  );
}

function Table({ head, rows }: { head: string[]; rows: React.ReactNode[][] }) {
  if (!rows.length) return <p className="text-muted-foreground">No data yet.</p>;
  return (
    <table className="w-full text-left">
      <thead className="text-xs text-muted-foreground">
        <tr>
          {head.map((h) => (
            <th key={h} className="py-1 pr-3 font-normal">
              {h}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {rows.map((r, i) => (
          <tr key={i} className="border-t">
            {r.map((c, j) => (
              <td key={j} className="py-1 pr-3">
                {c}
              </td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export default function AnalyticsPage() {
  const q = useQuery({
    queryKey: ["analytics", "efficiency"],
    queryFn: () => api.analytics.efficiency(),
    refetchInterval: 60_000,
  });
  const d = q.data;
  return (
    <>
      <PageHeader
        title="Analytics"
        description="Efficiency over the last 30 days. Tokens count cache reads at 10%."
      />
      {q.isPending && <LoadingRows rows={4} />}
      {q.isError && <ErrorBox error={q.error} />}
      {d && (
        <div className="space-y-6">
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
            {[
              ["Tokens per finished task", formatTokens(d.tokens_per_done_task)],
              ["Tasks finished", d.tasks_done],
              ["Wasted tokens", `${formatTokens(d.wasted_tokens)} of ${formatTokens(d.tokens)}`],
              ["Cache hit rate", `${d.cache_hit_pct}%`],
              ["Review rejections per task", d.review_rounds_per_task],
            ].map(([label, value]) => (
              <Card key={label}>
                <CardHeader>
                  <CardTitle className="text-xs font-normal text-muted-foreground">{label}</CardTitle>
                </CardHeader>
                <CardContent className="text-xl font-semibold">{value}</CardContent>
              </Card>
            ))}
          </div>
          {d.advice.length > 0 && (
            <Section title="Router suggestions (apply them in Settings → router)">
              {d.advice.map((a) => (
                <p key={a}>{a}</p>
              ))}
            </Section>
          )}
          <div className="grid gap-6 lg:grid-cols-2">
            <Section title="By agent">
              <Table
                head={["Agent", "Runs", "Tokens", "Wasted"]}
                rows={d.by_agent.map((g) => [g.name, g.runs, formatTokens(g.tokens), formatTokens(g.wasted)])}
              />
            </Section>
            <Section title="By model">
              <Table
                head={["Model", "Runs", "Tokens", "Wasted"]}
                rows={d.by_model.map((g) => [shortModel(g.name), g.runs, formatTokens(g.tokens), formatTokens(g.wasted)])}
              />
            </Section>
            <Section title="Most expensive tasks">
              <Table
                head={["Task", "Tokens", "Where it went"]}
                rows={d.top_tasks.map((t) => [
                  <Link key="t" className="hover:underline" href={`/tasks/${t.id}`}>
                    #{t.id} {t.title}
                  </Link>,
                  formatTokens(t.tokens),
                  Object.entries(t.by_kind)
                    .map(([k, v]) => `${k} ${formatTokens(v)}`)
                    .join(", "),
                ])}
              />
            </Section>
            <Section title="Developer success by complexity and model">
              <Table
                head={["Agent", "Complexity", "Model", "Succeeded", "Tokens"]}
                rows={d.router.map((r) => [
                  r.agent,
                  r.complexity,
                  shortModel(r.model),
                  `${r.succeeded}/${r.runs}`,
                  formatTokens(r.tokens),
                ])}
              />
            </Section>
            <Section title="Average context sent per run">
              <Table head={["Agent", "Tokens"]} rows={d.context_by_agent.map((c) => [c.name, formatTokens(c.tokens)])} />
            </Section>
            <Section title="Tasks finished per day">
              <Table head={["Day", "Tasks"]} rows={d.done_by_day.map((x) => [x.day, x.tasks])} />
            </Section>
          </div>
        </div>
      )}
    </>
  );
}
