"use client";

import { useQuery } from "@tanstack/react-query";
import { Presentation } from "lucide-react";
import { useState } from "react";

import { DemoCard, NotificationToggle } from "@/components/demo-view";
import { ErrorBox, LoadingRows, PageHeader } from "@/components/page";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";

const LATEST = 4;

export default function DemosPage() {
  const [all, setAll] = useState(false);
  const demos = useQuery({
    queryKey: ["demos", "list", {}],
    queryFn: () => api.demos.list(),
    refetchInterval: 30_000,
  });
  return (
    <>
      <PageHeader
        title="დემოები"
        description="რა ააწყო გუნდმა: მოკლე აღწერა, სურათები, შედეგები და ცოცხალი ნახვა. დაწერე, რა შეცვალონ."
        actions={<NotificationToggle />}
      />
      {demos.isPending && <LoadingRows rows={3} />}
      {demos.isError && <ErrorBox error={demos.error} />}
      {demos.data?.length === 0 && (
        <div className="flex flex-col items-center justify-center rounded-lg border border-dashed py-16 text-center text-sm text-muted-foreground">
          <Presentation className="mb-3 size-6" />
          დემოები ჯერ არ არის. ჩნდება, როცა ეტაპი ან მთელი მიზანი სრულდება.
        </div>
      )}
      <div className="grid gap-3 lg:grid-cols-2">
        {demos.data?.slice(0, all ? undefined : LATEST).map((d) => (
          <DemoCard key={d.id} demo={d} showProject />
        ))}
      </div>
      {(demos.data?.length ?? 0) > LATEST && (
        <Button variant="ghost" className="mt-3" onClick={() => setAll(!all)}>
          {all ? "მხოლოდ ბოლოები" : `კიდევ ${demos.data!.length - LATEST} ძველის ჩვენება`}
        </Button>
      )}
    </>
  );
}
