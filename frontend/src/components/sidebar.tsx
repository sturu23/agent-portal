"use client";

import { useQuery } from "@tanstack/react-query";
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
  Settings,
} from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { Suspense } from "react";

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

function SidebarFooter() {
  const cli = useQuery({
    queryKey: ["accounts", "claude-code"],
    queryFn: () => api.accounts.claudeCode(),
    refetchInterval: 60_000,
  });
  const budgets = useQuery({ queryKey: ["budgets"], queryFn: api.settings.budgets });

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
      <div className="flex items-center justify-between text-muted-foreground">
        <span>Budget left today</span>
        {/* Usage tracking arrives with runs in Phase 2; until then nothing is spent. */}
        <span className="font-mono text-foreground">
          {budgets.data ? formatTokens(budgets.data.daily_token_budget) : "—"}
        </span>
      </div>
    </div>
  );
}

function NavLinks({ pathname }: { pathname: string | null }) {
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
