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
      title="მუშაობს შენი დასტურის გარეშე; გკითხავს მხოლოდ მაშინ, როცა CTO ვერ წყვეტს"
    >
      <Plane className="size-3" /> ავტოპილოტი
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
      toast.success(enabled ? "ავტოპილოტი ჩაირთო" : "ავტოპილოტი გამოირთო: ისევ შენი დასტური დასჭირდებათ");
    },
    onError: (e) => toast.error(e.message),
  });
  return (
    <Card className={on ? "border-sky-700/60" : undefined}>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <Plane className="size-5 text-sky-400" /> ავტოპილოტი
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-2 text-sm">
        <div className="flex items-center gap-3">
          <Switch id="autopilot" checked={on} disabled={settings.isPending || save.isPending} onCheckedChange={(v) => save.mutate(v)} />
          <Label htmlFor="autopilot">{on ? "ჩართულია: გუნდი ჩემი დაუკითხავად მუშაობს" : "გამორთულია: გეგმები, შეერთება და ძვირი საქმე ჩემს დასტურს ელის"}</Label>
        </div>
        <p className="text-xs text-muted-foreground">
          გეგმას, შეერთებას, ხარჯს და Opus-ს დასტური აღარ სჭირდება (ლიმიტს გადაცილებული Opus Sonnet-ით იცვლება), მიზანზე CTO-ს გადაწყვეტილება საბოლოოა.
          გკითხავს მხოლოდ ორ შემთხვევაში: CTO გაჭედილ ტასკს ვერ წყვეტს, ან მიზანმა რაუნდების ლიმიტს მიაღწია. პროექტში ხელით ჩართული დასტური მაინც მოქმედებს.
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
      toast.success("შენახულია");
    },
    onError: (e) => toast.error(e.message),
  });
  return (
    <Card className={on ? "border-amber-700/60" : undefined}>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <Lightbulb className="size-5 text-amber-400" /> საკუთარი ინიციატივა
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-2 text-sm">
        <div className="flex items-center gap-3">
          <Switch id="initiative" checked={on} disabled={settings.isPending || save.isPending} onCheckedChange={(v) => save.mutate({ enabled: v })} />
          <Label htmlFor="initiative">{on ? "ჩართულია: თავისუფალი გუნდი თვითონ ეძებს საქმეს" : "გამორთულია: გუნდი მხოლოდ ჩემს დავალებებზე მუშაობს"}</Label>
        </div>
        <div className="flex items-center gap-3">
          <Switch id="initiative-always" checked={always} disabled={!on || save.isPending} onCheckedChange={(v) => save.mutate({ always: v })} />
          <Label htmlFor="initiative-always">იმუშავე სულ: დღიური შეზღუდვისა და ჩემი ლოდინის გარეშე</Label>
        </div>
        <p className="text-xs text-muted-foreground">
          ახალ საქმეს აღარ იწყებს, როცა კვირის ლიმიტის {value.max_weekly_pct ?? 50}% დაიხარჯა
          {always ? "." : ", და ელოდება, სანამ დემოებს ნახავ."} სხვა ზღვრები ქვემოთაა, `initiative`-ში.
        </p>
      </CardContent>
    </Card>
  );
}
