"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";

import { AutopilotSetting, InitiativeSetting } from "@/components/autopilot";
import { ErrorBox, LoadingRows, PageHeader } from "@/components/page";
import { TextSizeSetting } from "@/components/text-size-setting";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Textarea } from "@/components/ui/textarea";
import { api } from "@/lib/api";

const DESCRIPTIONS: Record<string, string> = {
  workers: "პაუზა და ერთდროული გაშვებების რაოდენობა. paused_until = როდის გაგრძელდება თავისით.",
  usage_limits: "მუშაობა ჩერდება, როცა Claude Pro-ს ხარჯი ამ %-ს მიაღწევს (5 საათი / 7 დღე), და განახლების შემდეგ გრძელდება.",
  provider: 'Claude Code CLI. system_prompt_mode: "replace" (ნაკლები ტოკენი) ან "append" (Claude Code-ის ინსტრუქციის შემდეგ).',
  pipeline: "რამდენჯერ ბრუნდება კოდი შემოწმებიდან, რამდენჯერ სწორდება ტესტები და რამდენჯერ მეორდება გაშვება.",
  dev_commands: "ბრძანებები, რომელთა გაშვებაც დეველოპერ აგენტებს შეუძლიათ. prefix = ნებისმიერი არგუმენტით, exact = მხოლოდ ზუსტად ეს, agents = რომელ აგენტებს.",
  smoke: "მიზნის დასრულებისას აპი ეშვება და მისამართები მოწმდება. ტოკენი არ იხარჯება; ჩავარდნისას იქმნება გასასწორებელი ტასკები.",
  goals: "როცა გეგმის ყველა ტასკი მზადაა, CTO ამოწმებს მიზანს: ასრულებს ან ამატებს ტასკებს (რაუნდებისა და ტასკების ზღვარი).",
  demos: "დემო ეტაპისა და მიზნის შემდეგ: სურათები, ქართული აღწერა (მაქს. სიტყვა) და ცოცხალი ნახვის დრო წუთებში.",
  pacing: "დღის ლიმიტი კვირის ლიმიტიდან: დარჩენილი ტოკენი განახლებამდე დღეებზე ნაწილდება, ღამის საათები night_weight-ჯერ ითვლება. დღიური ბიუჯეტი ზედა ზღვარია.",
  api_fallback: "Claude Pro-ს ლიმიტის პაუზისას მუშაობა გრძელდება ფასიანი API-თ (ANTHROPIC_API_KEY), დღეში daily_usd_cap-მდე. საწყისად გამორთულია.",
  autopilot: "ავტოპილოტის მთავარი ჩამრთველი (ამ გვერდის თავშიც არის).",
  initiative: "საკუთარი ინიციატივა: enabled = ჩართვა, always = სულ იმუშაოს, max_weekly_pct = კვირის ლიმიტის ზღვარი, max_per_day = შეკითხვა დღეში, max_tasks = ტასკი ერთ გეგმაში, max_unseen_demos = უნახავი დემოების ზღვარი.",
  wiki: "ცოდნის ბაზა: ბიბლიოთეკარი (Haiku) წერს პროექტის გვერდებს, როცა გუნდი თავისუფალია, დღეში ერთხელ. language = გვერდების ენა.",
  approvals: "რას სჭირდება შენი დასტური და ტოკენების ზღვარი, რომლის ზემოთაც გაშვებამდე გკითხავს.",
  context: "აგენტისთვის გადაცემული ტექსტისა და მეხსიერების ზღვრები.",
  router: "რომელი მოდელი რომელ ტასკს ერგება, როდის გადადის ძლიერზე და რა ხდება Opus-ის ლიმიტის ამოწურვისას.",
  budgets: "დღიური ტოკენების ლიმიტი. null = .env ფაილის მნიშვნელობა.",
  standup: "CTO-ს დღიური ანგარიში.",
  health: "პროექტის ჯანმრთელობის ქულის წონები.",
  pricing: "მოდელების პირობითი ფასი (დოლარი მილიონ ტოკენზე).",
};

const ORDER = Object.keys(DESCRIPTIONS);

function SettingCard({ k, value }: { k: string; value: unknown }) {
  const qc = useQueryClient();
  const original = JSON.stringify(value, null, 2);
  const [text, setText] = useState(original);
  let parseError: string | null = null;
  try {
    JSON.parse(text);
  } catch (e) {
    parseError = (e as Error).message;
  }
  const save = useMutation({
    mutationFn: () => api.settings.put(k, JSON.parse(text)),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["settings"] });
      qc.invalidateQueries({ queryKey: ["budgets"] });
      qc.invalidateQueries({ queryKey: ["worker"] });
      toast.success(`შენახულია: ${k}`);
    },
    onError: (e) => toast.error(e.message),
  });
  const dirty = text !== original;

  return (
    <Card>
      <CardHeader>
        <CardTitle className="font-mono">{k}</CardTitle>
        <p className="text-xs text-muted-foreground">{DESCRIPTIONS[k]}</p>
      </CardHeader>
      <CardContent className="space-y-2">
        <Textarea
          rows={Math.min(16, Math.max(4, text.split("\n").length))}
          className="font-mono text-xs"
          spellCheck={false}
          value={text}
          onChange={(e) => setText(e.target.value)}
        />
        <div className="flex items-center justify-between gap-2">
          <span className="text-xs text-destructive">{parseError}</span>
          <div className="flex gap-2">
            {dirty && (
              <Button size="sm" variant="ghost" onClick={() => setText(original)}>
                დაბრუნება
              </Button>
            )}
            <Button size="sm" disabled={!dirty || !!parseError || save.isPending} onClick={() => save.mutate()}>
              შენახვა
            </Button>
          </div>
        </div>
      </CardContent>
    </Card>
  );
}

export default function SettingsPage() {
  const settings = useQuery({ queryKey: ["settings"], queryFn: api.settings.all });
  const keys = settings.data
    ? [...ORDER.filter((k) => k in settings.data), ...Object.keys(settings.data).filter((k) => !ORDER.includes(k))]
    : [];

  return (
    <>
      <PageHeader
        title="პარამეტრები"
        description="საერთო პარამეტრები. მისამართები, პორტები, საქაღალდეები და გასაღებები .env ფაილშია."
      />
      <div className="mb-6 grid max-w-5xl gap-6 lg:grid-cols-2">
        <AutopilotSetting />
        <InitiativeSetting />
        <TextSizeSetting />
      </div>
      {settings.isPending && <LoadingRows rows={4} />}
      {settings.isError && <ErrorBox error={settings.error} />}
      <div className="grid gap-6 lg:grid-cols-2">
        {keys.map((k) => (
          <SettingCard key={`${k}:${JSON.stringify(settings.data?.[k])}`} k={k} value={settings.data?.[k]} />
        ))}
      </div>
    </>
  );
}
