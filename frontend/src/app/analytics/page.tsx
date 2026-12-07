"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";

import { ErrorBox, LoadingRows, PageHeader } from "@/components/page";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { api } from "@/lib/api";
import { formatTokens, shortModel } from "@/lib/format";
import { ka } from "@/lib/labels";

function Section({ title, hint, children }: { title: string; hint: string; children: React.ReactNode }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>{title}</CardTitle>
        <p className="text-xs text-muted-foreground">{hint}</p>
      </CardHeader>
      <CardContent className="overflow-x-auto text-sm">{children}</CardContent>
    </Card>
  );
}

function Table({ head, rows }: { head: string[]; rows: React.ReactNode[][] }) {
  if (!rows.length) return <p className="text-muted-foreground">მონაცემები ჯერ არ არის.</p>;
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
  const wastedPct = d && d.tokens ? Math.round((100 * d.wasted_tokens) / d.tokens) : 0;
  return (
    <>
      <PageHeader
        title="ანალიტიკა"
        description="რამდენი დაიხარჯა და რა მივიღეთ ბოლო 30 დღეში. ტოკენი არის მოდელის ხარჯის ერთეული: რაც ნაკლებია, მით უკეთესი."
      />
      {q.isPending && <LoadingRows rows={4} />}
      {q.isError && <ErrorBox error={q.error} />}
      {d && (
        <div className="space-y-6">
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
            {[
              ["ტოკენი ერთ შესრულებულ ტასკზე", formatTokens(d.tokens_per_done_task), "საშუალო ფასი ერთი საქმისა. კლება კარგია."],
              ["შესრულებული ტასკები", d.tasks_done, "რამდენი საქმე შევიდა პროექტში."],
              [
                "უშედეგოდ დახარჯული",
                `${wastedPct}%`,
                `${formatTokens(d.wasted_tokens)} ${formatTokens(d.tokens)}-დან: ჩავარდნილ ან გაჭედილ საქმეზე. კლება კარგია.`,
              ],
              ["ქეშიდან წაკითხული", `${d.cache_hit_pct}%`, "ხელახლა გამოყენებული ტექსტი, რომელიც 10-ჯერ იაფია. ზრდა კარგია."],
              ["დაწუნება ერთ ტასკზე", d.review_rounds_per_task, "საშუალოდ რამდენჯერ დააბრუნა შემმოწმებელმა კოდი. 0-თან ახლოს კარგია."],
            ].map(([label, value, hint]) => (
              <Card key={label}>
                <CardHeader>
                  <CardTitle className="text-xs font-normal text-muted-foreground">{label}</CardTitle>
                </CardHeader>
                <CardContent>
                  <p className="text-xl font-semibold">{value}</p>
                  <p className="mt-1 text-xs text-muted-foreground">{hint}</p>
                </CardContent>
              </Card>
            ))}
          </div>
          {d.advice.length > 0 && (
            <Section title="რჩევები" hint="სად შეიძლება უფრო იაფი მოდელი. თავისით არაფერი იცვლება: პარამეტრები → router.">
              {d.advice.map((a) => (
                <p key={a}>{a}</p>
              ))}
            </Section>
          )}
          <div className="grid gap-6 lg:grid-cols-2">
            <Section title="აგენტების მიხედვით" hint="ვინ რამდენს ხარჯავს და რამდენი წავიდა ფუჭად.">
              <Table
                head={["აგენტი", "გაშვება", "ტოკენი", "ფუჭად"]}
                rows={d.by_agent.map((g) => [ka(g.name), g.runs, formatTokens(g.tokens), formatTokens(g.wasted)])}
              />
            </Section>
            <Section title="მოდელების მიხედვით" hint="haiku ყველაზე იაფია, sonnet საშუალო, opus ყველაზე ძვირი და ძლიერი.">
              <Table
                head={["მოდელი", "გაშვება", "ტოკენი", "ფუჭად"]}
                rows={d.by_model.map((g) => [shortModel(g.name), g.runs, formatTokens(g.tokens), formatTokens(g.wasted)])}
              />
            </Section>
            <Section title="ყველაზე ძვირი ტასკები" hint="თუ ტასკი ძვირია, ხშირად ზედმეტად დიდი იყო ან რამდენჯერმე გაკეთდა.">
              <Table
                head={["ტასკი", "ტოკენი", "რაზე დაიხარჯა"]}
                rows={d.top_tasks.map((t) => [
                  <Link key="t" className="hover:underline" href={`/tasks/${t.id}`}>
                    #{t.id} {t.title}
                  </Link>,
                  formatTokens(t.tokens),
                  Object.entries(t.by_kind)
                    .map(([k, v]) => `${ka(k)} ${formatTokens(v)}`)
                    .join(", "),
                ])}
              />
            </Section>
            <Section title="დეველოპერების წარმატება" hint="რამდენი გაშვება დასრულდა წარმატებით. სირთულე 1 (მარტივი) – 5 (რთული).">
              <Table
                head={["აგენტი", "სირთულე", "მოდელი", "წარმატებული", "ტოკენი"]}
                rows={d.router.map((r) => [
                  ka(r.agent),
                  r.complexity,
                  shortModel(r.model),
                  `${r.succeeded}/${r.runs}`,
                  formatTokens(r.tokens),
                ])}
              />
            </Section>
            <Section title="საშუალო კონტექსტი" hint="რამდენი ტექსტი მიეწოდება აგენტს ერთ გაშვებაზე. კლება კარგია.">
              <Table head={["აგენტი", "ტოკენი"]} rows={d.context_by_agent.map((c) => [ka(c.name), formatTokens(c.tokens)])} />
            </Section>
            <Section title="დღეში შესრულებული ტასკები" hint="გუნდის ტემპი.">
              <Table head={["დღე", "ტასკი"]} rows={d.done_by_day.map((x) => [x.day, x.tasks])} />
            </Section>
          </div>
        </div>
      )}
    </>
  );
}
