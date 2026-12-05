"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  BarChart3,
  Bot,
  BookOpen,
  CheckSquare,
  FolderKanban,
  Inbox,
  KeyRound,
  LayoutDashboard,
  Pause,
  Play,
  Presentation,
  Settings,
} from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { Suspense } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";
import { formatTokens } from "@/lib/format";
import { cn } from "@/lib/utils";

const NAV = [
  { href: "/", label: "Overview", icon: LayoutDashboard },
  { href: "/projects", label: "Projects", icon: FolderKanban },
  { href: "/agents", label: "Agents", icon: Bot },
  { href: "/tasks", label: "Tasks", icon: CheckSquare },
  { href: "/activity", label: "Activity", icon: Activity },
  { href: "/approvals", label: "Approvals", icon: Inbox },
  { href: "/demos", label: "Demos", icon: Presentation },
  { href: "/analytics", label: "Analytics", icon: BarChart3 },
  { href: "/knowledge", label: "Knowledge", icon: BookOpen },
  { href: "/accounts", label: "Accounts", icon: KeyRound },
  { href: "/settings", label: "Settings", icon: Settings },
];

const STATUS_DOT: Record<string, string> = {
  ok: "bg-emerald-500",
  limited: "bg-amber-500",
  not_logged_in: "bg-amber-500",
  not_installed: "bg-red-500",
  error: "bg-red-500",
  unknown: "bg-zinc-500",
};

function pct(v: unknown): string {
  return typeof v === "number" ? `${Math.round(v)}%` : "—";
}

function WorkerSwitch() {
  const qc = useQueryClient();
  const worker = useQuery({ queryKey: ["worker"], queryFn: api.worker.status, refetchInterval: 15_000 });
  const toggle = useMutation({
    mutationFn: () => (worker.data?.paused ? api.worker.resume() : api.worker.pause({ reason: "paused by user" })),
    onSuccess: (w) => {
      qc.setQueryData(["worker"], w);
      toast.success(w.paused ? "Workers paused" : "Workers resumed");
    },
    onError: (e) => toast.error(e.message),
  });

  const w = worker.data;
  if (!w) return null;
  const left = Math.max(w.today_allowance - w.tokens_today, 0);
  const until = w.paused_until ? new Date(w.paused_until).toLocaleString() : null;
  const reset = w.weekly_resets_at
    ? new Date(w.weekly_resets_at).toLocaleString(undefined, { weekday: "short", hour: "2-digit", minute: "2-digit" })
    : null;
  return (
    <>
      <div className="flex items-center gap-2">
        <span className={cn("size-2 shrink-0 rounded-full", w.paused ? "bg-amber-500" : "bg-emerald-500")} />
        <span className="font-medium">Worker</span>
        <span className="text-muted-foreground">
          {w.paused ? "paused" : w.running.length ? `running ${w.running.length}` : "idle"}
        </span>
        <Button
          size="xs"
          variant={w.paused ? "default" : "outline"}
          className="ml-auto h-6 px-2"
          disabled={toggle.isPending}
          onClick={() => toggle.mutate()}
          title={w.paused ? "Resume all workers" : "Kill switch: stop starting new runs"}
        >
          {w.paused ? <Play className="size-3" /> : <Pause className="size-3" />}
          {w.paused ? "Resume" : "Pause"}
        </Button>
      </div>
      {w.paused && w.paused_reason && (
        <p className="truncate text-amber-500" title={until ? `${w.paused_reason} (until ${until})` : w.paused_reason}>
          {w.paused_reason}
        </p>
      )}
      <div className="flex items-center justify-between text-muted-foreground">
        <span title="Today's share of the weekly Claude limit (nights count double); the daily cap is the upper limit">
          Today&apos;s allowance
        </span>
        <span
          className="font-mono text-foreground"
          title={`${w.tokens_today.toLocaleString()} of ${w.today_allowance.toLocaleString()} used · daily cap ${w.daily_token_cap.toLocaleString()}
${w.allowance_note}`}
        >
          {formatTokens(left)} / {formatTokens(w.today_allowance)}
        </span>
      </div>
      <div className="flex items-center justify-between text-muted-foreground">
        <span>Weekly used</span>
        <span className="font-mono text-foreground" title={reset ? `7-day window resets ${reset}` : "No usage reported yet"}>
          {pct(w.usage?.seven_day_pct)}
          {reset && <span className="text-muted-foreground"> · resets {reset}</span>}
        </span>
      </div>
      {w.api_fallback_enabled && (
        <div className="flex items-center justify-between text-muted-foreground">
          <span title="While Claude Pro usage pauses the worker, runs bill the Anthropic API">API fallback</span>
          <span className="font-mono text-foreground">
            ${w.api_cost_today_usd.toFixed(2)} / ${w.api_daily_usd_cap.toFixed(2)}
          </span>
        </div>
      )}
      <div className="flex items-center justify-between text-muted-foreground">
        <span>Claude usage 5h</span>
        <span
          className="font-mono text-foreground"
          title={`Auto-pause at ${w.usage_limits.pause_at_five_hour_pct}% (5h) / ${w.usage_limits.pause_at_seven_day_pct}% (7d)`}
        >
          {pct(w.usage?.five_hour_pct)}
        </span>
      </div>
    </>
  );
}

function SidebarFooter() {
  const cli = useQuery({
    queryKey: ["accounts", "claude-code"],
    queryFn: () => api.accounts.claudeCode(),
    refetchInterval: 60_000,
  });

  const status = cli.data?.status ?? (cli.isError ? "error" : "unknown");
  return (
    <div className="space-y-2 border-t border-sidebar-border p-3 text-xs">
      <div className="flex items-center gap-2">
        <span className={cn("size-2 shrink-0 rounded-full", STATUS_DOT[status])} />
        <span className="truncate font-medium">Claude Code</span>
        <span className="ml-auto text-muted-foreground">
          {cli.data?.subscription_type ?? status.replaceAll("_", " ")}
        </span>
      </div>
      <WorkerSwitch />
    </div>
  );
}

function NavLinks({ pathname }: { pathname: string | null }) {
  const pending = useQuery({
    queryKey: ["approvals", "pending"],
    queryFn: () => api.approvals.list({ status: "pending" }),
    refetchInterval: 30_000,
  });
  const waiting = pending.data?.length ?? 0;
  const demoCounts = useQuery({
    queryKey: ["demos", "counts"],
    queryFn: api.demos.counts,
    refetchInterval: 30_000,
  });
  const newDemos = demoCounts.data?.unseen ?? 0;
  return (
    <>
      {NAV.map(({ href, label, icon: Icon }) => {
        const active = pathname != null && (href === "/" ? pathname === "/" : pathname.startsWith(href));
        return (
          <Link
            key={href}
            href={href}
            className={cn(
              "flex items-center gap-2.5 rounded-md px-2.5 py-1.5 text-sm transition-colors",
              active
                ? "bg-sidebar-accent text-sidebar-accent-foreground font-medium"
                : "text-muted-foreground hover:bg-sidebar-accent/60 hover:text-sidebar-foreground",
            )}
          >
            <Icon className="size-4" />
            {label}
            {href === "/approvals" && waiting > 0 && (
              <span className="ml-auto rounded-full bg-amber-500/20 px-1.5 text-[0.8125rem] font-medium text-amber-300">
                {waiting}
              </span>
            )}
            {href === "/demos" && newDemos > 0 && (
              <span
                className="ml-auto rounded-full bg-emerald-500/20 px-1.5 text-[0.8125rem] font-medium text-emerald-300"
                title={`${newDemos} new demo${newDemos > 1 ? "s" : ""}`}
              >
                {newDemos}
              </span>
            )}
          </Link>
        );
      })}
    </>
  );
}

function ActiveNavLinks() {
  return <NavLinks pathname={usePathname()} />;
}

export function Sidebar() {
  return (
    <aside className="flex h-screen w-56 shrink-0 flex-col border-r border-sidebar-border bg-sidebar text-sidebar-foreground">
      <div className="flex h-14 items-center gap-2 px-4 font-semibold tracking-tight">
        <Bot className="size-5 text-primary" />
        Agent Portal
      </div>
      <nav className="flex-1 space-y-0.5 overflow-y-auto px-2 py-2">
        {/* usePathname() is request-time data; render plain links until it streams in. */}
        <Suspense fallback={<NavLinks pathname={null} />}>
          <ActiveNavLinks />
        </Suspense>
      </nav>
      <SidebarFooter />
    </aside>
  );
}
