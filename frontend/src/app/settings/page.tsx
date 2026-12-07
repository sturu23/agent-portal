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
  workers: "Pause switch and parallel runs. paused_until = automatic resume time.",
  usage_limits:
    "Auto-pause the worker when Claude Pro usage reaches these % (5-hour / 7-day window); it resumes after the reset.",
  provider: 'Claude Code CLI. system_prompt_mode: "replace" (fewer tokens) or "append" (after Claude Code\'s own prompt).',
  pipeline: "Review rounds, check-fix attempts and provider retries.",
  dev_commands:
    "Shell commands developer agents may run in their worktree (tests, lint, build). prefix = with any arguments, exact = only that command line. agents = which agents get them.",
  smoke:
    "Smoke check after a goal's tasks are merged: QA starts the app (FastAPI / Next.js / Vite, or project config) and probes its routes. No tokens. Failures create fix tasks.",
  goals:
    "Goal loop: when all tasks of a plan are done the CTO checks the goal and completes it or adds follow-up tasks (max rounds, max tasks per round).",
  demos:
    "Demo checkpoints after each finished milestone and goal: screenshots (Playwright, from the smoke run), Georgian summary (Haiku, max words), live preview time limit in minutes.",
  pacing:
    "Today's token allowance follows the weekly Claude limit: the tokens left up to the 7-day pause % are spread over the days until the reset, night hours (local) count night_weight times. The daily budget stays the upper limit.",
  api_fallback:
    "While Claude Pro usage pauses the worker, keep working through the same CLI billed to ANTHROPIC_API_KEY (.env), up to daily_usd_cap per day. Off by default.",
  autopilot: "Autopilot master switch (also at the top of this page).",
  initiative:
    "Own initiative: when idle the CTO may start a goal. Stops at max_weekly_pct of the weekly limit, max_per_day questions, max_tasks per goal, and while max_unseen_demos demos are unread.",
  wiki: "Knowledge wiki: the Librarian (Haiku) writes project pages while the team is idle, once a day at most. language = page language.",
  approvals: "Approval gates and the token threshold that requires approval before a run.",
  context: "Context pack size limits and memory settings.",
  router: "Model routing rules, escalation chain and Opus over-budget behaviour.",
  budgets: "Daily token budgets. null = use the value from .env.",
  standup: "Daily CTO standup report.",
  health: "Weights for the project health score.",
  pricing: "Equivalent-cost pricing per model (USD per million tokens).",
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
      toast.success(`Saved '${k}'`);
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
                Revert
              </Button>
            )}
            <Button size="sm" disabled={!dirty || !!parseError || save.isPending} onClick={() => save.mutate()}>
              Save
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
        title="Settings"
        description="Global settings stored in the database. Hosts, ports, paths and secrets live in .env."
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
