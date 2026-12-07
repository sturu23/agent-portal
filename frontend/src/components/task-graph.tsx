"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";

import { LoadingRows } from "@/components/page";
import { ka } from "@/lib/labels";
import { api, type Task } from "@/lib/api";

/** Dependency graph as columns: a task sits one column after its deepest dependency. */
export function TaskGraph({ projectId }: { projectId: number }) {
  const tasks = useQuery({
    queryKey: ["tasks", "graph", projectId],
    queryFn: () => api.tasks.list({ project_id: projectId }),
    refetchInterval: 15_000,
  });
  if (tasks.isPending) return <LoadingRows rows={3} />;
  const all = (tasks.data ?? []).filter((t) => t.status !== "cancelled");
  const byId = new Map(all.map((t) => [t.id, t]));
  const depth = new Map<number, number>();
  const level = (t: Task): number => {
    const known = depth.get(t.id);
    if (known !== undefined) return known;
    depth.set(t.id, 0); // the backend forbids cycles; this also stops any
    const deps = (t.depends_on ?? []).map((d) => byId.get(d)).filter((d): d is Task => !!d);
    const value = deps.length ? Math.max(...deps.map(level)) + 1 : 0;
    depth.set(t.id, value);
    return value;
  };
  const columns: Task[][] = [];
  for (const t of [...all].sort((a, b) => a.id - b.id)) (columns[level(t)] ??= []).push(t);
  if (!all.length) return <p className="text-sm text-muted-foreground">ტასკები ჯერ არ არის.</p>;
  return (
    <div className="flex gap-4 overflow-x-auto pb-2">
      {columns.map((column, i) => (
        <div key={i} className="w-60 shrink-0 space-y-2">
          <p className="text-xs text-muted-foreground">ნაბიჯი {i + 1}</p>
          {column.map((t) => (
            <Link key={t.id} href={`/tasks/${t.id}`} className="block rounded-md border p-2 text-sm hover:bg-accent/40">
              <p>
                #{t.id} {t.title}
              </p>
              <p className="text-xs text-muted-foreground">
                {ka(t.status)}
                {t.depends_on?.length ? ` · ჯერ: ${t.depends_on.map((d) => `#${d}`).join(", ")}` : ""}
              </p>
            </Link>
          ))}
        </div>
      ))}
    </div>
  );
}
