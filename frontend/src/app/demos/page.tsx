"use client";

import { useQuery } from "@tanstack/react-query";
import { Presentation } from "lucide-react";

import { DemoCard, NotificationToggle } from "@/components/demo-view";
import { ErrorBox, LoadingRows, PageHeader } from "@/components/page";
import { api } from "@/lib/api";

export default function DemosPage() {
  const demos = useQuery({
    queryKey: ["demos", "list", {}],
    queryFn: () => api.demos.list(),
    refetchInterval: 30_000,
  });
  return (
    <>
      <PageHeader
        title="Demos"
        description="What the team built at each finished milestone and goal: summary, screenshots, results, live preview. Tell them what to change."
        actions={<NotificationToggle />}
      />
      {demos.isPending && <LoadingRows rows={3} />}
      {demos.isError && <ErrorBox error={demos.error} />}
      {demos.data?.length === 0 && (
        <div className="flex flex-col items-center justify-center rounded-lg border border-dashed py-16 text-center text-sm text-muted-foreground">
          <Presentation className="mb-3 size-6" />
          No demos yet. A demo appears when a milestone or a whole goal is done.
        </div>
      )}
      <div className="grid gap-3 lg:grid-cols-2">
        {demos.data?.map((d) => (
          <DemoCard key={d.id} demo={d} showProject />
        ))}
      </div>
    </>
  );
}
