"use client";

import { useQuery } from "@tanstack/react-query";

import { ErrorBox, LoadingRows, PageHeader } from "@/components/page";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { api } from "@/lib/api";
import { timeAgo } from "@/lib/format";

export default function ActivityPage() {
  // Polling until the SSE live feed arrives in Phase 2.
  const events = useQuery({
    queryKey: ["events", "all"],
    queryFn: () => api.events.list({ limit: 200 }),
    refetchInterval: 5_000,
  });

  return (
    <>
      <PageHeader title="Activity" description="Every action in the system. Live streaming arrives in Phase 2." />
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
                <span className="min-w-0 flex-1 truncate">{e.message}</span>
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
