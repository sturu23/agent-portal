"use client";

import { useQuery } from "@tanstack/react-query";
import { Check, ChevronDown, ChevronRight, Clock, Loader2, Minus, X } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useState } from "react";

import { ErrorBox, LoadingRows, PageHeader } from "@/components/page";
import { formatDuration, ModelBadge, StatusBadge } from "@/components/task-bits";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { Switch } from "@/components/ui/switch";
import { WorkerPausedBanner } from "@/components/worker-paused-banner";
import { ka } from "@/lib/labels";
import { api, type AgentActivity, type PipelineTask, type PortalEvent } from "@/lib/api";
import { formatTokens, timeAgo } from "@/lib/format";
import { ACTIVITY_KEY, type LiveStatus, useLiveStatus } from "@/lib/live-events";
import { cn } from "@/lib/utils";

const LIVE: Record<LiveStatus, { label: string; dot: string }> = {
  live: { label: "პირდაპირი", dot: "bg-emerald-500" },
  connecting: { label: "უკავშირდება…", dot: "bg-zinc-500" },
  reconnecting: { label: "ხელახლა უკავშირდება…", dot: "bg-amber-500" },
};

const AGENT_STATE: Record<string, { label: string; dot: string }> = {
  working: { label: "მუშაობს", dot: "bg-violet-500 animate-pulse" },
  waiting: { label: "ელოდება", dot: "bg-sky-500" },
  blocked: { label: "გაჭედილია", dot: "bg-amber-500" },
  idle: { label: "თავისუფალია", dot: "bg-zinc-600" },
};

/** Re-render every second (client clock only; no server polling). */
function useNow(active: boolean): number {
  // 0 until mounted: Date.now() is not allowed while prerendering (cacheComponents).
  const [now, setNow] = useState(0);
  useEffect(() => {
    const tick = () => setNow(Date.now());
    const first = setTimeout(tick, 0);
    const id = active ? setInterval(tick, 1000) : undefined;
    return () => {
      clearTimeout(first);
      if (id) clearInterval(id);
    };
  }, [active]);
  return now;
}

function elapsed(since: string | null | undefined, now: number): string {
  if (!since || !now) return "—";
  return formatDuration(Math.max(0, now - new Date(since).getTime()));
}

// --- 1. Agents --------------------------------------------------------------------------

function TracePanel({ runId }: { runId: number }) {
  // Refreshed by live `step` frames (throttled), not by polling.
  const run = useQuery({ queryKey: ["run", runId], queryFn: () => api.runs.get(runId) });
  if (run.isPending) return <LoadingRows rows={2} />;
  if (run.isError) return <ErrorBox error={run.error} />;
  return (
    <div className="max-h-96 divide-y overflow-y-auto rounded-md border font-mono text-xs leading-normal">
      {run.data.steps.map((s) => (
        <div key={s.id} className="flex gap-2 px-2 py-1">
          <span className="w-6 shrink-0 text-right text-muted-foreground">{s.seq}</span>
          <span className={cn("w-20 shrink-0", s.type === "tool_use" ? "text-violet-300" : "text-muted-foreground")}>
            {s.type === "tool_use" ? s.tool_name : s.type.replace("_", " ")}
          </span>
          <span className="min-w-0 flex-1 whitespace-pre-wrap break-words">
            {s.type === "tool_use" ? s.input_excerpt : (s.output_excerpt ?? s.input_excerpt)}
          </span>
        </div>
      ))}
      {run.data.steps.length === 0 && <p className="px-2 py-1 text-muted-foreground">ნაბიჯები ჯერ არ არის.</p>}
    </div>
  );
}

function AgentCard({
  a,
  now,
  open,
  onToggle,
}: {
  a: AgentActivity;
  now: number;
  open: boolean;
  onToggle: () => void;
}) {
  const st = AGENT_STATE[a.status];
  const cur = a.current;
  return (
    <Card className={cn("gap-0 py-0 transition-colors", open && "md:col-span-2 xl:col-span-3", a.status === "blocked" && "border-amber-700/60")}>
      <button type="button" onClick={onToggle} className="w-full space-y-2 p-3 text-left hover:bg-accent/30">
        <div className="flex items-center gap-2">
          <span className={cn("size-2.5 shrink-0 rounded-full", st.dot)} />
          <span className="font-medium">{a.name}</span>
          <span className="text-xs text-muted-foreground">{st.label}</span>
          <span className="ml-auto text-muted-foreground">
            {open ? <ChevronDown className="size-4" /> : <ChevronRight className="size-4" />}
          </span>
        </div>

        {cur && (
          <>
            <div className="text-sm">
              <span className="text-muted-foreground">{cur.project_name ?? "—"} · </span>
              {cur.task_id ? `#${cur.task_id} ${cur.task_title ?? ""}` : ka(cur.kind)}
            </div>
            <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
              <ModelBadge model={cur.model} />
              <Badge variant="outline" className="text-[0.8125rem]">{ka(cur.kind)}</Badge>
              <span className="tabular-nums">{elapsed(cur.started_at, now)}</span>
              <span>· {formatTokens(cur.tokens)} ტოკენი</span>
            </div>
            <ul className="space-y-0.5 text-xs">
              {a.steps.map((s) => (
                <li key={s.seq} className="truncate text-violet-200/90">
                  › {s.text}
                </li>
              ))}
              {a.steps.length === 0 && <li className="text-muted-foreground">იწყებს…</li>}
            </ul>
          </>
        )}
        {!cur && a.focus_task && (
          <div className="text-sm">
            <span className="text-muted-foreground">{a.focus_task.project_name} · </span>#{a.focus_task.task_id}{" "}
            {a.focus_task.task_title}
            {a.detail && (
              <p className={cn("mt-0.5 line-clamp-2 text-xs", a.status === "blocked" ? "text-amber-400" : "text-muted-foreground")}>
                {a.detail}
              </p>
            )}
          </div>
        )}
        {!cur && !a.focus_task && <p className="text-xs text-muted-foreground">ახლა საქმე არ აქვს.</p>}
      </button>

      {open && (
        <CardContent className="grid gap-4 border-t p-3 lg:grid-cols-2">
          <div className="min-w-0">
            <div className="mb-1.5 text-xs font-medium text-muted-foreground">რას აკეთებს ახლა</div>
            {cur ? <TracePanel runId={cur.run_id} /> : <p className="text-xs text-muted-foreground">ახლა არ მუშაობს.</p>}
            {cur?.task_id && (
              <Link href={`/tasks/${cur.task_id}`} className="mt-2 inline-block text-xs hover:underline">
                Open task #{cur.task_id} →
              </Link>
            )}
          </div>
          <div className="min-w-0">
            <div className="mb-1.5 text-xs font-medium text-muted-foreground">ბოლო {a.recent.length} გაშვება</div>
            <div className="divide-y rounded-md border text-xs">
              {a.recent.map((r) => (
                <Link
                  key={r.run_id}
                  href={r.task_id ? `/tasks/${r.task_id}` : "#"}
                  className="flex items-center gap-2 px-2 py-1.5 hover:bg-accent/40"
                  title={r.summary}
                >
                  <StatusBadge status={r.verdict === "rejected" ? "rejected" : r.status} />
                  <span className="min-w-0 flex-1 truncate">
                    {r.task_id ? `#${r.task_id} ${r.task_title ?? ""}` : ka(r.kind)}
                  </span>
                  <span className="shrink-0 tabular-nums text-muted-foreground">
                    {formatTokens(r.tokens)} · {formatDuration(r.duration_ms)}
                  </span>
                </Link>
              ))}
              {a.recent.length === 0 && <p className="px-2 py-1.5 text-muted-foreground">გაშვებები ჯერ არ ყოფილა.</p>}
            </div>
          </div>
        </CardContent>
      )}
    </Card>
  );
}

// --- 2. Pipeline ------------------------------------------------------------------------

const STAGE_ICON: Record<string, { icon: React.ReactNode; cls: string; title: string }> = {
  done: { icon: <Check className="size-3" />, cls: "border-emerald-600 text-emerald-400", title: "დასრულდა" },
  running: { icon: <Loader2 className="size-3 animate-spin" />, cls: "border-violet-500 text-violet-300", title: "მიმდინარეობს" },
  waiting: { icon: <Clock className="size-3" />, cls: "border-amber-500 text-amber-400", title: "ელოდება" },
  failed: { icon: <X className="size-3" />, cls: "border-red-600 text-red-400", title: "ჩავარდა" },
  skipped: { icon: <Minus className="size-3" />, cls: "border-zinc-700 text-zinc-400", title: "გამოტოვდა" },
  cancelled: { icon: <Minus className="size-3" />, cls: "border-zinc-700 text-zinc-400", title: "გაუქმდა" },
  pending: { icon: null, cls: "border-zinc-700 text-zinc-400", title: "ჯერ არ მისულა" },
};

function PipelineRow({ t }: { t: PipelineTask }) {
  const router = useRouter();
  return (
    <div
      role="link"
      tabIndex={0}
      onClick={() => router.push(`/tasks/${t.id}`)}
      onKeyDown={(e) => e.key === "Enter" && router.push(`/tasks/${t.id}`)}
      className="flex cursor-pointer flex-wrap items-center gap-x-4 gap-y-2 px-4 py-2.5 text-sm hover:bg-accent/30"
    >
      <div className="min-w-0 flex-1 basis-56">
        <div className="truncate">
          <span className="text-muted-foreground">#{t.id}</span> {t.title}
        </div>
        {t.blocked_reason && (t.status === "blocked" || t.status === "failed") && (
          <div className="truncate text-xs text-amber-400">{t.blocked_reason}</div>
        )}
      </div>
      <div className="flex items-center">
        {t.stages.map((s, i) => {
          const ic = STAGE_ICON[s.state] ?? STAGE_ICON.pending;
          return (
            <div key={s.key} className="flex items-center">
              {i > 0 && <span className={cn("h-px w-3", s.state === "pending" ? "bg-zinc-700" : "bg-zinc-500")} />}
              <span
                className={cn("flex items-center gap-1 rounded-full border px-2 py-0.5 text-xs", ic.cls)}
                title={`${s.label}: ${ic.title}`}
              >
                {ic.icon}
                {s.label}
              </span>
            </div>
          );
        })}
      </div>
      <div className="flex w-40 shrink-0 justify-end gap-2 text-xs text-muted-foreground">
        {t.review_round > 0 && <span>შემოწმება {t.review_round}</span>}
        {t.retries > 0 && <span>ხელახლა {t.retries}</span>}
        <span title={t.updated_at}>{timeAgo(t.updated_at)}</span>
      </div>
    </div>
  );
}

// --- 3. Log -----------------------------------------------------------------------------

const SYSTEM_PREFIXES = ["agent.", "settings.", "account."];

function Log() {
  const [open, setOpen] = useState(false);
  const [project, setProject] = useState("");
  const [actor, setActor] = useState("");
  const [type, setType] = useState("");
  const [system, setSystem] = useState(false);
  // Initial page from the DB; new events are pushed into this cache by the live feed.
  const events = useQuery({
    queryKey: ["events", "all"],
    queryFn: () => api.events.list({ limit: 200 }),
    staleTime: Infinity,
  });
  const projects = useQuery({ queryKey: ["projects"], queryFn: api.projects.list });
  const all = useMemo(() => events.data ?? [], [events.data]);
  const actors = useMemo(() => [...new Set(all.map((e) => e.actor))].sort(), [all]);
  const types = useMemo(() => [...new Set(all.map((e) => e.type.split(".")[0]))].sort(), [all]);
  const shown = all.filter(
    (e: PortalEvent) =>
      (system || !SYSTEM_PREFIXES.some((p) => e.type.startsWith(p))) &&
      (!project || String(e.project_id) === project) &&
      (!actor || e.actor === actor) &&
      (!type || e.type.startsWith(`${type}.`)),
  );
  const select = "h-10 rounded-md border bg-background px-3 text-sm";

  return (
    <section>
      <button
        type="button"
        onClick={() => setOpen(!open)}
        className="mb-2 flex items-center gap-1 text-sm font-semibold"
      >
        {open ? <ChevronDown className="size-4" /> : <ChevronRight className="size-4" />} Log
        <span className="font-normal text-muted-foreground">({shown.length})</span>
      </button>
      {open && (
        <>
          <div className="mb-2 flex flex-wrap items-center gap-2">
            <select className={select} value={project} onChange={(e) => setProject(e.target.value)}>
              <option value="">ყველა პროექტი</option>
              {projects.data?.map((p) => (
                <option key={p.id} value={p.id}>{p.name}</option>
              ))}
            </select>
            <select className={select} value={actor} onChange={(e) => setActor(e.target.value)}>
              <option value="">ყველა აგენტი</option>
              {actors.map((a) => (
                <option key={a} value={a}>{a}</option>
              ))}
            </select>
            <select className={select} value={type} onChange={(e) => setType(e.target.value)}>
              <option value="">ყველა ტიპი</option>
              {types.map((t) => (
                <option key={t} value={t}>{t}</option>
              ))}
            </select>
            <label className="ml-2 flex items-center gap-2 text-xs text-muted-foreground">
              <Switch checked={system} onCheckedChange={setSystem} size="sm" /> სისტემური მოვლენებიც
            </label>
          </div>
          {events.isError && <ErrorBox error={events.error} />}
          <Card className="py-0">
            <CardContent className="divide-y p-0">
              {shown.length === 0 && <p className="px-4 py-3 text-sm text-muted-foreground">მოვლენები არ მოიძებნა.</p>}
              {shown.map((e) => (
                <div key={e.id} className="flex items-center gap-3 px-4 py-2 text-sm">
                  {e.type === "demo.ready" ? (
                    <Badge className="shrink-0 bg-emerald-600 text-[0.8125rem] text-white">დემო მზადაა</Badge>
                  ) : (
                    <Badge variant="outline" className="shrink-0 font-mono text-[0.8125rem]">{e.type}</Badge>
                  )}
                  {e.type.startsWith("demo.") && (e.data as { demo_id?: number } | null)?.demo_id ? (
                    <Link
                      href={`/demos/${(e.data as { demo_id: number }).demo_id}`}
                      className="min-w-0 flex-1 truncate hover:underline"
                    >
                      {e.message}
                    </Link>
                  ) : e.task_id ? (
                    <Link href={`/tasks/${e.task_id}`} className="min-w-0 flex-1 truncate hover:underline">
                      {e.message}
                    </Link>
                  ) : (
                    <span className="min-w-0 flex-1 truncate">{e.message}</span>
                  )}
                  <span className="shrink-0 text-xs text-muted-foreground">{e.actor}</span>
                  <span className="w-16 shrink-0 text-right text-xs text-muted-foreground" title={e.ts}>
                    {timeAgo(e.ts)}
                  </span>
                </div>
              ))}
            </CardContent>
          </Card>
        </>
      )}
    </section>
  );
}

// --- Page -------------------------------------------------------------------------------

export default function ActivityPage() {
  // One request; kept current by the SSE feed (events invalidate it, step frames patch it).
  const overview = useQuery({ queryKey: ACTIVITY_KEY, queryFn: api.activity.overview, staleTime: Infinity });
  const live = LIVE[useLiveStatus()];
  const [openAgent, setOpenAgent] = useState<number | null>(null);
  const anyWorking = overview.data?.agents.some((a) => a.status === "working") ?? false;
  const now = useNow(anyWorking);

  return (
    <>
      <PageHeader
        title="აქტივობა"
        description="რას აკეთებს თითო აგენტი და რომელ ეტაპზეა თითო ტასკი."
        actions={
          <span className="flex items-center gap-2 text-xs text-muted-foreground">
            <span className={cn("size-2 rounded-full", live.dot)} />
            {live.label}
          </span>
        }
      />
      {overview.isPending && <LoadingRows rows={4} />}
      {overview.isError && <ErrorBox error={overview.error} />}
      <WorkerPausedBanner className="mb-6" />
      {overview.data && (
        <div className="space-y-8">
          <section>
            <h2 className="mb-3 text-xl font-semibold">აგენტები</h2>
            <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
              {overview.data.agents.map((a) => (
                <AgentCard
                  key={a.id}
                  a={a}
                  now={now}
                  open={openAgent === a.id}
                  onToggle={() => setOpenAgent(openAgent === a.id ? null : a.id)}
                />
              ))}
            </div>
          </section>

          <section>
            <h2 className="mb-3 text-xl font-semibold">
              ტასკების ეტაპები <span className="font-normal text-muted-foreground">· მიმდინარე და ბოლო 24 საათი</span>
            </h2>
            {overview.data.pipeline.length === 0 && (
              <p className="rounded-lg border border-dashed py-8 text-center text-sm text-muted-foreground">
                აქტიური ტასკი არ არის.
              </p>
            )}
            <div className="space-y-4">
              {overview.data.pipeline.map((g) => (
                <div key={g.project_id}>
                  <Link href={`/projects/${g.project_id}`} className="mb-1 inline-block text-xs font-medium text-muted-foreground hover:underline">
                    {g.project_name}
                  </Link>
                  <Card className="py-0">
                    <CardContent className="divide-y p-0">
                      {g.tasks.map((t) => (
                        <PipelineRow key={t.id} t={t} />
                      ))}
                    </CardContent>
                  </Card>
                </div>
              ))}
            </div>
          </section>

          <Log />
        </div>
      )}
    </>
  );
}
