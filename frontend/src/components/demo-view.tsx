"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CircleCheck,
  CircleX,
  ExternalLink,
  Image as ImageIcon,
  Loader2,
  MessageSquare,
  Play,
  Presentation,
  RefreshCw,
  Send,
  Square,
} from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";

import { ErrorBox } from "@/components/page";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Textarea } from "@/components/ui/textarea";
import {
  api,
  type Demo,
  type DemoEndpoint,
  type DemoExample,
  type DemoPreview,
  type DemoScreenshot,
  type DemoTaskResult,
} from "@/lib/api";
import { timeAgo } from "@/lib/format";
import { cn } from "@/lib/utils";

const BUSY_PREVIEW = ["requested", "starting", "stop_requested"];

function capture(d: Demo) {
  const c = (d.capture ?? {}) as {
    screenshots?: DemoScreenshot[];
    endpoints?: DemoEndpoint[];
    examples?: DemoExample[];
    notes?: string[];
  };
  return {
    screenshots: c.screenshots ?? [],
    endpoints: c.endpoints ?? [],
    examples: c.examples ?? [],
    notes: c.notes ?? [],
  };
}

export function DemoStatusBadge({ demo }: { demo: Demo }) {
  if (demo.status !== "ready") {
    return (
      <Badge variant="outline" className="border-violet-500 bg-violet-500/10 text-violet-300">
        <Loader2 className="size-3 animate-spin" /> {demo.status === "smoke" ? "starting the app" : "preparing"}
      </Badge>
    );
  }
  if (!demo.seen_at) {
    return <Badge className="bg-emerald-600 text-white">new</Badge>;
  }
  return (
    <Badge variant="outline" className="border-emerald-700 text-emerald-400">
      ready
    </Badge>
  );
}

/** Compact card: Goals tab and the Demos list. */
export function DemoCard({ demo, showProject = false }: { demo: Demo; showProject?: boolean }) {
  const { screenshots, endpoints } = capture(demo);
  const shot = screenshots[0];
  return (
    <Link
      href={`/demos/${demo.id}`}
      className={cn(
        "flex gap-4 rounded-lg border p-3 transition-colors hover:bg-accent/40",
        demo.status === "ready" && !demo.seen_at && "border-emerald-700/70",
      )}
    >
      <div className="flex h-20 w-32 shrink-0 items-center justify-center overflow-hidden rounded-md border bg-muted/40">
        {shot ? (
          // eslint-disable-next-line @next/next/no-img-element -- served by the API, not optimizable
          <img src={api.demos.screenshotUrl(demo.id, shot.file)} alt={shot.path} className="size-full object-cover object-top" />
        ) : (
          <Presentation className="size-6 text-muted-foreground" />
        )}
      </div>
      <div className="min-w-0 flex-1 space-y-1">
        <div className="flex items-center gap-2">
          <span className="text-xs uppercase tracking-wide text-muted-foreground">
            {demo.kind === "goal" ? "Goal demo" : "Milestone demo"}
            {showProject && ` · ${demo.project_name}`}
          </span>
          <span className="ml-auto">
            <DemoStatusBadge demo={demo} />
          </span>
        </div>
        <div className="truncate font-medium">{demo.title}</div>
        <p className="line-clamp-2 text-sm text-muted-foreground">
          {demo.summary ??
            (demo.status === "ready"
              ? `${screenshots.length} screenshots · ${endpoints.length} endpoints`
              : "Preparing screenshots and a summary…")}
        </p>
        <p className="text-xs text-muted-foreground">
          {timeAgo(demo.ready_at ?? demo.created_at)}
          {demo.feedback_state && ` · feedback ${demo.feedback_state}`}
        </p>
      </div>
    </Link>
  );
}

function PreviewControls({ demo }: { demo: Demo }) {
  const qc = useQueryClient();
  const pending = useRef<Window | null>(null);
  const p = (demo.preview ?? {}) as DemoPreview;
  const state = p.state ?? "stopped";

  const onUpdate = (d: Demo) => qc.setQueryData(["demos", d.id], d);
  const start = useMutation({
    mutationFn: () => api.demos.preview(demo.id),
    onSuccess: onUpdate,
    onError: (e) => {
      pending.current?.close();
      pending.current = null;
      toast.error(e.message);
    },
  });
  const stop = useMutation({
    mutationFn: () => api.demos.stopPreview(demo.id),
    onSuccess: onUpdate,
    onError: (e) => toast.error(e.message),
  });

  // The tab is opened in the click (popup blockers); it gets the URL once the app is up.
  useEffect(() => {
    const tab = pending.current;
    if (!tab) return;
    if (state === "running" && p.url) {
      tab.location.href = p.url;
      pending.current = null;
    } else if (state === "failed" || state === "stopped") {
      tab.close();
      pending.current = null;
    }
  }, [state, p.url]);

  const open = () => {
    if (state === "running" && p.url) {
      window.open(p.url, "_blank", "noopener");
      return;
    }
    const tab = window.open("about:blank", "_blank");
    if (tab) {
      tab.document.title = "Starting preview…";
      tab.document.body.innerHTML =
        '<p style="font:16px system-ui;padding:2rem;color:#888">Starting the app from main… this tab opens it when it is ready.</p>';
    }
    pending.current = tab;
    start.mutate();
  };

  const expires = p.expires_at ? new Date(p.expires_at) : null;
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <Button onClick={open} disabled={start.isPending || BUSY_PREVIEW.includes(state)}>
          {BUSY_PREVIEW.includes(state) ? <Loader2 className="size-4 animate-spin" /> : <ExternalLink className="size-4" />}
          {state === "running" ? "Open live preview" : BUSY_PREVIEW.includes(state) ? "Starting preview…" : "Open live preview"}
        </Button>
        {(state === "running" || state === "starting" || state === "requested") && (
          <Button variant="outline" onClick={() => stop.mutate()} disabled={stop.isPending}>
            <Square className="size-4" /> Stop preview
          </Button>
        )}
        {state === "running" && p.url && (
          <span className="text-xs text-muted-foreground">
            <a href={p.url} target="_blank" rel="noreferrer" className="font-mono hover:underline">
              {p.url}
            </a>
            {expires && ` · stops automatically at ${expires.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`}
          </span>
        )}
        {state === "running" && p.docs_url && (
          <a
            href={p.docs_url}
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground hover:underline"
          >
            <ExternalLink className="size-3" /> API docs
          </a>
        )}
      </div>
      {state === "failed" && p.error && (
        <pre className="max-h-40 overflow-auto whitespace-pre-wrap rounded-md border border-red-900/60 bg-red-950/30 p-2 text-xs text-red-300">
          The preview did not start: {p.error}
        </pre>
      )}
      {state === "stopped" && p.stopped_reason && (
        <p className="text-xs text-muted-foreground">Last preview {p.stopped_reason}.</p>
      )}
    </div>
  );
}

/** Write the summary again (Haiku); optionally retake the screenshots from main first. */
function RegenerateButtons({ demo }: { demo: Demo }) {
  const qc = useQueryClient();
  const regen = useMutation({
    mutationFn: (screenshots: boolean) => api.demos.regenerate(demo.id, screenshots),
    onSuccess: (d) => {
      qc.setQueryData(["demos", d.id], d);
      qc.invalidateQueries({ queryKey: ["demos"] });
    },
    onError: (e) => toast.error(e.message),
  });
  return (
    <div className="flex flex-wrap gap-2">
      <Button variant="outline" size="sm" onClick={() => regen.mutate(false)} disabled={regen.isPending}>
        <RefreshCw className="size-4" /> Regenerate summary
      </Button>
      <Button variant="ghost" size="sm" onClick={() => regen.mutate(true)} disabled={regen.isPending}>
        <ImageIcon className="size-4" /> Retake screenshots
      </Button>
    </div>
  );
}

function FeedbackBox({ demo }: { demo: Demo }) {
  const qc = useQueryClient();
  const [text, setText] = useState("");
  const send = useMutation({
    mutationFn: (t: string) => api.demos.feedback(demo.id, t),
    onSuccess: (d) => {
      qc.setQueryData(["demos", d.id], d);
      qc.invalidateQueries({ queryKey: ["demos"] });
      qc.invalidateQueries({ queryKey: ["projects"] });
      setText("");
      toast.success(d.feedback ? "Feedback sent: the CTO turns it into tasks" : "Noted: the team continues");
    },
    onError: (e) => toast.error(e.message),
  });
  const result = (demo.feedback_result ?? {}) as { summary?: string; task_ids?: number[]; error?: string };
  const busy = demo.feedback_state === "queued" || demo.feedback_state === "processing";

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <MessageSquare className="size-5" /> Your feedback
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        {demo.feedback && (
          <div className="rounded-md border bg-muted/30 p-3">
            <p className="whitespace-pre-wrap">{demo.feedback}</p>
            <p className="mt-2 flex items-center gap-2 text-xs text-muted-foreground">
              {busy && <Loader2 className="size-3 animate-spin" />}
              {demo.feedback_state === "queued" && "Waiting for the CTO…"}
              {demo.feedback_state === "processing" && "The CTO is turning it into tasks…"}
              {demo.feedback_state === "done" && (
                <>
                  <CircleCheck className="size-3 text-emerald-400" />
                  {result.summary}
                  {!!result.task_ids?.length && ` · ${result.task_ids.length} new tasks: `}
                  {result.task_ids?.map((id) => (
                    <Link key={id} href={`/tasks/${id}`} className="font-mono hover:underline">
                      #{id}
                    </Link>
                  ))}
                </>
              )}
              {(demo.feedback_state === "rejected" || demo.feedback_state === "failed") && (
                <span className="text-amber-400">{result.error}</span>
              )}
            </p>
          </div>
        )}
        <Textarea
          value={text}
          onChange={(e) => setText(e.target.value)}
          rows={4}
          placeholder="What should change? e.g. “The play button is too small; add a speed slider.” The CTO turns it into follow-up tasks (one goal round)."
          disabled={busy || demo.status !== "ready"}
        />
        <div className="flex flex-wrap gap-2">
          <Button disabled={!text.trim() || busy || send.isPending} onClick={() => send.mutate(text)}>
            <Send className="size-4" /> Send feedback
          </Button>
          <Button variant="outline" disabled={busy || send.isPending || demo.status !== "ready"} onClick={() => send.mutate("")}>
            <CircleCheck className="size-4" /> Looks good, continue
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}

function Screenshots({ demo }: { demo: Demo }) {
  const { screenshots, notes } = capture(demo);
  if (!screenshots.length) {
    return (
      <p className="flex items-center gap-2 text-sm text-muted-foreground">
        <ImageIcon className="size-4" />
        No screenshots{notes.length ? `: ${notes.join("; ")}` : " (no web pages were found or the smoke check is off)"}.
      </p>
    );
  }
  return (
    <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
      {screenshots.map((s) => {
        const url = api.demos.screenshotUrl(demo.id, s.file);
        return (
          <a key={s.file} href={url} target="_blank" rel="noreferrer" className="group space-y-1">
            {/* eslint-disable-next-line @next/next/no-img-element -- served by the API */}
            <img src={url} alt={s.path} className="w-full rounded-md border transition-opacity group-hover:opacity-90" />
            <p className="truncate text-xs text-muted-foreground">
              <span className="font-mono">{s.path}</span>
              {s.title && ` · ${s.title}`}
            </p>
          </a>
        );
      })}
    </div>
  );
}

function Endpoints({ demo }: { demo: Demo }) {
  const { endpoints, examples } = capture(demo);
  if (!endpoints.length && !examples.length) return null;
  const byPath = new Map(examples.map((e) => [`${e.method} ${e.path}`, e]));
  const rows = endpoints.length
    ? endpoints
    : examples.map((e) => ({ app: e.app, method: e.method, path: e.path, summary: "" }));
  return (
    <Card>
      <CardHeader>
        <CardTitle>API endpoints</CardTitle>
      </CardHeader>
      <CardContent className="space-y-1 text-sm">
        {rows.map((e) => {
          const ex = byPath.get(`${e.method} ${e.path}`);
          return (
            <details key={`${e.app}${e.method}${e.path}`} className="rounded-md border px-3 py-2">
              <summary className={cn("flex cursor-pointer items-center gap-3", !ex && "cursor-default")}>
                <span className="w-14 font-mono text-xs font-semibold text-sky-400">{e.method}</span>
                <span className="font-mono">{e.path}</span>
                {e.summary && <span className="truncate text-muted-foreground">{e.summary}</span>}
                {ex && (
                  <span className={cn("ml-auto font-mono text-xs", ex.status < 400 ? "text-emerald-400" : "text-red-400")}>
                    {ex.status}
                  </span>
                )}
              </summary>
              {ex && (
                <div className="mt-2 space-y-1">
                  <p className="font-mono text-xs text-muted-foreground">
                    curl {ex.method === "GET" ? "" : `-X ${ex.method} `}
                    &lt;app&gt;{ex.path}
                  </p>
                  <pre className="max-h-64 overflow-auto rounded bg-muted/40 p-2 text-xs">{ex.body || "(empty)"}</pre>
                </div>
              )}
            </details>
          );
        })}
      </CardContent>
    </Card>
  );
}

function Results({ demo }: { demo: Demo }) {
  const r = (demo.results ?? {}) as { tasks?: DemoTaskResult[]; smoke?: string | null };
  const tasks = r.tasks ?? [];
  const all = tasks.flatMap((t) => t.checks);
  const tests = all.filter((c) => c.kind === "test");
  const checks = all.filter((c) => c.kind !== "test");
  const count = (list: typeof all) =>
    list.length ? `${list.filter((c) => c.passed).length}/${list.length} passed` : "none ran";
  const smokeFailed = r.smoke?.includes("FAILED") || r.smoke?.includes("did not start");
  return (
    <Card>
      <CardHeader>
        <CardTitle>Checks, tests and smoke</CardTitle>
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        <div className="flex flex-wrap gap-4">
          <span>Checks: <b>{count(checks)}</b></span>
          <span>Tests: <b>{count(tests)}</b></span>
          <span>
            Smoke:{" "}
            <b className={smokeFailed ? "text-red-400" : r.smoke ? "text-emerald-400" : ""}>
              {r.smoke ? (smokeFailed ? "failed" : "passed") : "not run"}
            </b>
          </span>
        </div>
        {r.smoke && <pre className="whitespace-pre-wrap rounded bg-muted/40 p-2 text-xs">{r.smoke}</pre>}
        <div className="divide-y rounded-md border">
          {tasks.map((t) => (
            <div key={t.id} className="flex flex-wrap items-center gap-2 px-3 py-2">
              <Link href={`/tasks/${t.id}`} className="min-w-0 flex-1 truncate hover:underline">
                <span className="font-mono text-xs text-muted-foreground">#{t.id}</span> {t.title}
              </Link>
              {t.checks.length === 0 && <span className="text-xs text-muted-foreground">no checks recorded</span>}
              {t.checks.map((c) => (
                <Badge
                  key={c.name}
                  variant="outline"
                  title={c.note || undefined}
                  className={cn("font-mono text-xs", c.passed ? "border-emerald-700 text-emerald-400" : "border-red-700 text-red-400")}
                >
                  {c.passed ? <CircleCheck className="size-3" /> : <CircleX className="size-3" />}
                  {c.name}
                </Badge>
              ))}
            </div>
          ))}
          {tasks.length === 0 && <p className="px-3 py-2 text-muted-foreground">No finished tasks.</p>}
        </div>
      </CardContent>
    </Card>
  );
}

/** Full demo page: summary, preview, screenshots, endpoints, results, feedback. */
export function DemoDetail({ id }: { id: number }) {
  const qc = useQueryClient();
  const demo = useQuery({
    queryKey: ["demos", id],
    queryFn: () => api.demos.get(id),
    refetchInterval: (q) => {
      const d = q.state.data;
      if (!d) return false;
      const state = ((d.preview ?? {}) as DemoPreview).state ?? "";
      const busy =
        d.status !== "ready" || BUSY_PREVIEW.includes(state) || d.feedback_state === "queued" || d.feedback_state === "processing";
      return busy ? 1_500 : 30_000;
    },
  });
  const seen = useMutation({
    mutationFn: () => api.demos.seen(id),
    onSuccess: (d) => {
      qc.setQueryData(["demos", id], d);
      qc.invalidateQueries({ queryKey: ["demos", "counts"] });
    },
  });
  const ready = demo.data?.status === "ready";
  const unseen = ready && !demo.data?.seen_at;
  useEffect(() => {
    if (unseen && !seen.isPending) seen.mutate();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once per new demo
  }, [unseen]);

  if (demo.isError) return <ErrorBox error={demo.error} />;
  const d = demo.data;
  if (!d) return <Loader2 className="size-5 animate-spin text-muted-foreground" />;

  return (
    <div className="space-y-6">
      <div className="space-y-2">
        <div className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
          <Link href={`/projects/${d.project_id}`} className="hover:underline">
            {d.project_name}
          </Link>
          <span>·</span>
          <span>{d.kind === "goal" ? "Goal demo" : "Milestone demo"}</span>
          {d.round > 0 && <span>· after {d.round} follow-up round{d.round > 1 ? "s" : ""}</span>}
          <span>· {timeAgo(d.ready_at ?? d.created_at)}</span>
          <DemoStatusBadge demo={d} />
        </div>
        <h1 className="text-2xl font-semibold tracking-tight">{d.title}</h1>
      </div>

      {!ready && (
        <div className="flex items-center gap-2 rounded-md border border-violet-700/60 px-3 py-2 text-sm text-violet-200">
          <Loader2 className="size-4 animate-spin" />
          {d.status === "smoke" ? "QA is starting the app for screenshots…" : "Writing the summary…"}
        </div>
      )}

      <Card className="border-primary/40">
        <CardHeader>
          <CardTitle>What was built and how to use it</CardTitle>
        </CardHeader>
        <CardContent className="space-y-4">
          {d.summary ? (
            <p lang="ka" className="whitespace-pre-wrap text-base leading-relaxed">
              {d.summary}
            </p>
          ) : (
            <p className="text-sm text-muted-foreground">
              {ready ? `No summary${d.summary_error ? `: ${d.summary_error}` : ""}.` : "…"}
            </p>
          )}
          {ready && <PreviewControls demo={d} />}
          {ready && <RegenerateButtons demo={d} />}
        </CardContent>
      </Card>

      <section className="space-y-3">
        <h2 className="flex items-center gap-2 text-lg font-semibold">
          <Play className="size-4" /> Screenshots
        </h2>
        <Screenshots demo={d} />
      </section>

      <Endpoints demo={d} />
      {ready && <Results demo={d} />}
      <FeedbackBox demo={d} />
    </div>
  );
}

/** Ask once for browser notifications (must come from a click). */
export function NotificationToggle() {
  const [perm, setPerm] = useState<NotificationPermission | "unsupported">("default");
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- reads a browser-only API after mount
    setPerm(typeof Notification === "undefined" ? "unsupported" : Notification.permission);
  }, []);
  if (perm === "unsupported" || perm === "granted") {
    return perm === "granted" ? (
      <span className="text-xs text-muted-foreground">Browser notifications are on</span>
    ) : null;
  }
  return (
    <Button
      variant="outline"
      size="sm"
      disabled={perm === "denied"}
      onClick={async () => setPerm(await Notification.requestPermission())}
      title={perm === "denied" ? "Blocked in the browser's site settings" : undefined}
    >
      {perm === "denied" ? "Notifications blocked" : "Notify me when a demo is ready"}
    </Button>
  );
}
