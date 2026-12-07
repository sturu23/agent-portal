"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { api, type Project } from "@/lib/api";

type Config = {
  approvals?: { approve_plan?: boolean; approve_merge?: boolean };
  checks?: { name: string; cmd: string; cwd?: string }[];
  demo?: { pause_after_demo?: boolean };
  [k: string]: unknown;
};

function checksToText(checks: Config["checks"]): string {
  return (checks ?? []).map((c) => `${c.name}: ${c.cmd}${c.cwd ? `  @ ${c.cwd}` : ""}`).join("\n");
}

function textToChecks(text: string): Config["checks"] | undefined {
  const lines = text.split("\n").map((l) => l.trim()).filter(Boolean);
  if (!lines.length) return undefined; // auto-detect
  return lines.map((line, i) => {
    const [main, cwd] = line.split(/\s+@\s+/);
    const idx = main.indexOf(": ");
    return idx > 0
      ? { name: main.slice(0, idx), cmd: main.slice(idx + 2), ...(cwd ? { cwd } : {}) }
      : { name: `check ${i + 1}`, cmd: main, ...(cwd ? { cwd } : {}) };
  });
}

/** Per-project approval gates and check commands (stored in project.config). */
export function PipelineSettings({ project }: { project: Project }) {
  const qc = useQueryClient();
  const config = (project.config ?? {}) as Config;
  const eff = project.effective_approvals as { approve_plan?: boolean; approve_merge?: boolean };
  const [plan, setPlan] = useState(config.approvals?.approve_plan ?? eff.approve_plan ?? true);
  const [merge, setMerge] = useState(config.approvals?.approve_merge ?? eff.approve_merge ?? true);
  const [checks, setChecks] = useState(checksToText(config.checks));
  const [pauseAfterDemo, setPauseAfterDemo] = useState(config.demo?.pause_after_demo ?? false);

  const save = useMutation({
    mutationFn: () => {
      const next: Config = {
        ...config,
        approvals: { ...config.approvals, approve_plan: plan, approve_merge: merge },
        demo: { ...config.demo, pause_after_demo: pauseAfterDemo },
      };
      const parsed = textToChecks(checks);
      if (parsed) next.checks = parsed;
      else delete next.checks;
      return api.projects.update(project.id, { config: next });
    },
    onSuccess: (p) => {
      qc.setQueryData(["projects", project.id], p);
      toast.success("შენახულია");
    },
    onError: (e) => toast.error(e.message),
  });

  return (
    <Card>
      <CardHeader>
        <CardTitle>ეტაპები</CardTitle>
      </CardHeader>
      <CardContent className="space-y-4 text-sm">
        <div className="flex items-center gap-3">
          <Switch checked={plan} onCheckedChange={setPlan} id="gate-plan" />
          <Label htmlFor="gate-plan">CTO-ს გეგმას მე ვამტკიცებ, სანამ ტასკები დაიწყება</Label>
        </div>
        <div className="flex items-center gap-3">
          <Switch checked={merge} onCheckedChange={setMerge} id="gate-merge" />
          <Label htmlFor="gate-merge">
            თითო შეერთებას მე ვამტკიცებ (გამორთული = შემოწმების შემდეგ თავისით ერთდება)
          </Label>
        </div>
        <div className="flex items-center gap-3">
          <Switch checked={pauseAfterDemo} onCheckedChange={setPauseAfterDemo} id="demo-pause" />
          <Label htmlFor="demo-pause">
            დემოს შემდეგ პაუზა, სანამ აზრს არ დავწერ
          </Label>
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="checks">შესამოწმებელი ბრძანებები</Label>
          <Textarea
            id="checks"
            value={checks}
            onChange={(e) => setChecks(e.target.value)}
            rows={3}
            className="font-mono text-xs"
            placeholder={"ცარიელი = თავისით პოულობს (ruff, pytest, npm lint/typecheck/test).\nთითო ხაზზე: სახელი: ბრძანება  @ საქაღალდე\nunit: python -m pytest -q  @ backend"}
          />
          <p className="text-xs text-muted-foreground">
            `python` პროექტის საკუთარ venv-ში ეშვება. დამოკიდებულებები თავისით ყენდება, როცა
            requirements/pyproject/package ფაილები იცვლება.
          </p>
        </div>
        <Button size="sm" disabled={save.isPending} onClick={() => save.mutate()}>
          შენახვა
        </Button>
      </CardContent>
    </Card>
  );
}
