"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";

import { ErrorBox, LoadingRows, PageHeader } from "@/components/page";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { api } from "@/lib/api";
import { timeAgo } from "@/lib/format";
import { type LiveStatus, useLiveStatus } from "@/lib/live-events";
import { cn } from "@/lib/utils";

const LIVE: Record<LiveStatus, { label: string; dot: string }> = {
  live: { label: "Live", dot: "bg-emerald-500" },
  connecting: { label: "Connecting…", dot: "bg-zinc-500" },
  reconnecting: { label: "Reconnecting…", dot: "bg-amber-500" },
};

export default function ActivityPage() {
  // Initial page from the DB; new events are pushed into this cache by the live feed.
  const events = useQuery({
    queryKey: ["events", "all"],
    queryFn: () => api.events.list({ limit: 200 }),
    staleTime: Infinity,
  });
  const live = LIVE[useLiveStatus()];

  return (
    <>
      <PageHeader
        title="Activity"
        description="Every action in the system, live."
        actions={
          <span className="flex items-center gap-2 text-xs text-muted-foreground">
            <span className={cn("size-2 rounded-full", live.dot)} />
            {live.label}
          </span>
        }
      />
      {events.isPending && <LoadingRows rows={6} />}
      {events.isError && <ErrorBox error={events.error} />}
      {events.data?.length === 0 && (
        <p className="text-sm text-muted-foreground">Nothing has happened yet.</p>
      )}
      {!!events.data?.length && (
        <Card>
          <CardContent className="divide-y p-0">
            {events.data.map((e) => (
              <div key={e.id} className="flex items-center gap-3 px-4 py-2.5 text-sm">
                <Badge variant="outline" className="shrink-0 font-mono text-[10px]">
                  {e.type}
                </Badge>
                {e.task_id ? (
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
      )}
    </>
  );
}
