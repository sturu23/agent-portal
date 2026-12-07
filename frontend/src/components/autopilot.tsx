"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Lightbulb, Plane } from "lucide-react";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { api } from "@/lib/api";

export function AutopilotBadge({ on }: { on: boolean | undefined }) {
  if (!on) return null;
  return (
    <Badge
      variant="outline"
      className="border-sky-600 bg-sky-500/10 text-sky-300"
      title="Runs without asking you: only a CTO escalation or a goal at its round limit asks"
    >
      <Plane className="size-3" /> Autopilot
    </Badge>
  );
}

/** Global switch (Settings → `autopilot.enabled`). */
export function AutopilotSetting() {
  const qc = useQueryClient();
  const settings = useQuery({ queryKey: ["settings"], queryFn: api.settings.all });
  const value = (settings.data?.autopilot ?? { enabled: true }) as { enabled?: boolean };
  const on = value.enabled ?? true;
  const save = useMutation({
    mutationFn: (enabled: boolean) => api.settings.put("autopilot", { ...value, enabled }),
    onSuccess: (_, enabled) => {
      qc.invalidateQueries({ queryKey: ["settings"] });
      qc.invalidateQueries({ queryKey: ["projects"] });
      toast.success(enabled ? "Autopilot on" : "Autopilot off: the approval gates apply again");
    },
    onError: (e) => toast.error(e.message),
  });
  return (
    <Card className={on ? "border-sky-700/60" : undefined}>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <Plane className="size-5 text-sky-400" /> Autopilot
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-2 text-sm">
        <div className="flex items-center gap-3">
          <Switch id="autopilot" checked={on} disabled={settings.isPending || save.isPending} onCheckedChange={(v) => save.mutate(v)} />
          <Label htmlFor="autopilot">{on ? "On: the team works without asking me" : "Off: plans, merges and big runs wait for my approval"}</Label>
        </div>
        <p className="text-xs text-muted-foreground">
          No plan, merge, cost or Opus approvals (Opus over budget drops to Sonnet); the CTO&apos;s goal decisions are
          final. Only two things still ask you: a CTO triage that escalates a blocked task, and a goal that reached
          max_goal_rounds. New projects start with their approvals off; a gate you switch on in a project still applies.
        </p>
      </CardContent>
    </Card>
  );
}

/** Own-initiative switch (Settings → `initiative.enabled`). */
export function InitiativeSetting() {
  const qc = useQueryClient();
  const settings = useQuery({ queryKey: ["settings"], queryFn: api.settings.all });
  const value = (settings.data?.initiative ?? {}) as { enabled?: boolean; always?: boolean; max_weekly_pct?: number };
  const on = value.enabled ?? false;
  const always = value.always ?? false;
  const save = useMutation({
    mutationFn: (change: { enabled?: boolean; always?: boolean }) =>
      api.settings.put("initiative", { ...value, ...change }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["settings"] });
      toast.success("Own initiative saved");
    },
    onError: (e) => toast.error(e.message),
  });
  return (
    <Card className={on ? "border-amber-700/60" : undefined}>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <Lightbulb className="size-5 text-amber-400" /> Own initiative
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-2 text-sm">
        <div className="flex items-center gap-3">
          <Switch id="initiative" checked={on} disabled={settings.isPending || save.isPending} onCheckedChange={(v) => save.mutate({ enabled: v })} />
          <Label htmlFor="initiative">{on ? "On: an idle team looks for useful work" : "Off: the team only works on my goals"}</Label>
        </div>
        <div className="flex items-center gap-3">
          <Switch id="initiative-always" checked={always} disabled={!on || save.isPending} onCheckedChange={(v) => save.mutate({ always: v })} />
          <Label htmlFor="initiative-always">Keep working: no daily limit, no waiting for me</Label>
        </div>
        <p className="text-xs text-muted-foreground">
          Starts nothing once {value.max_weekly_pct ?? 50}% of the weekly Claude limit is used
          {always ? "." : ", and waits while you have unread demos."} Limits are in the `initiative` setting below.
        </p>
      </CardContent>
    </Card>
  );
}
