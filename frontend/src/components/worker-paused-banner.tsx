"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { PauseCircle, Play } from "lucide-react";
import Link from "next/link";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";

/** Loud notice while the worker is paused: nothing starts, so say why and until when. */
export function WorkerPausedBanner({ className }: { className?: string }) {
  const qc = useQueryClient();
  // Same query as the sidebar switch; worker.* events refresh it.
  const worker = useQuery({ queryKey: ["worker"], queryFn: api.worker.status, refetchInterval: 15_000 });
  const resume = useMutation({
    mutationFn: api.worker.resume,
    onSuccess: (w) => {
      qc.setQueryData(["worker"], w);
      toast.success("მუშაობა გაგრძელდა");
    },
    onError: (e) => toast.error(e.message),
  });
  const w = worker.data;
  if (!w?.paused) return null;
  const until = w.paused_until ? new Date(w.paused_until).toLocaleString() : null;
  const usage = (w.paused_reason ?? "").toLowerCase().includes("usage");

  return (
    <div
      className={`flex flex-wrap items-start gap-3 rounded-md border border-amber-700/60 bg-amber-950/30 px-4 py-3 text-sm text-amber-200 ${className ?? ""}`}
    >
      <PauseCircle className="mt-0.5 size-5 shrink-0 text-amber-400" />
      <div className="min-w-0 flex-1 space-y-1">
        <p className="font-medium">
          მუშაობა შეჩერებულია: ახალ საქმეს არავინ იწყებს{until ? ` ${until}-მდე` : ", სანამ არ გააგრძელებ"}.
        </p>
        <p className="text-amber-200/80">მიზეზი: {w.paused_reason ?? "შეჩერებულია"}</p>
        {usage && (
          <p className="text-xs text-amber-200/70">
            ეს Claude-ის ლიმიტის დაცვაა. ახლა გაგრძელება მხოლოდ შემდეგ გაშვებამდე იმოქმედებს, თუ ლიმიტი
            ისევ გადაჭარბებულია; გასაგრძელებლად აწიე <code>usage_limits</code> აქ:{" "}
            <Link href="/settings" className="underline">
              პარამეტრები
            </Link>
            .
          </p>
        )}
      </div>
      <Button size="sm" variant="outline" disabled={resume.isPending} onClick={() => resume.mutate()}>
        <Play className="size-3.5" /> გაგრძელება
      </Button>
    </div>
  );
}
