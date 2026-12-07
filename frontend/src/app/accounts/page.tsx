"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, CircleAlert, RefreshCw, XCircle } from "lucide-react";
import { useState } from "react";

import { ErrorBox, LoadingRows, PageHeader } from "@/components/page";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { api, type ClaudeCodeStatus } from "@/lib/api";
import { timeAgo } from "@/lib/format";

function Check({ ok, warn, label }: { ok: boolean; warn?: boolean; label: React.ReactNode }) {
  const Icon = ok ? CheckCircle2 : warn ? CircleAlert : XCircle;
  const color = ok ? "text-emerald-500" : warn ? "text-amber-500" : "text-red-500";
  return (
    <div className="flex items-center gap-2 text-sm">
      <Icon className={`size-4 ${color}`} />
      {label}
    </div>
  );
}

function Row({ k, v }: { k: string; v: React.ReactNode }) {
  return (
    <div className="flex justify-between gap-4 py-1 text-sm">
      <span className="text-muted-foreground">{k}</span>
      <span className="truncate text-right font-mono text-xs">{v ?? "—"}</span>
    </div>
  );
}

function Hint({ s }: { s: ClaudeCodeStatus }) {
  if (s.status === "not_installed")
    return (
      <p className="text-sm text-muted-foreground">
        დააყენე Claude Code CLI ისე, რომ <code>claude</code> PATH-ში იყოს, ან მიუთითე{" "}
        <code>CLAUDE_BIN</code> ფაილში <code>.env</code>. იხილე README → Prerequisites.
      </p>
    );
  if (s.status === "not_logged_in")
    return (
      <p className="text-sm text-muted-foreground">
        ტერმინალში გაუშვი <code>claude auth login</code> და განაახლე გვერდი.
      </p>
    );
  return null;
}

export default function AccountsPage() {
  const qc = useQueryClient();
  const [refreshing, setRefreshing] = useState(false);
  const cli = useQuery({ queryKey: ["accounts", "claude-code"], queryFn: () => api.accounts.claudeCode() });
  const apiKey = useQuery({ queryKey: ["accounts", "api-key"], queryFn: api.accounts.apiKey });

  const refresh = async () => {
    setRefreshing(true);
    try {
      qc.setQueryData(["accounts", "claude-code"], await api.accounts.claudeCode(true));
    } finally {
      setRefreshing(false);
    }
  };

  return (
    <>
      <PageHeader
        title="ანგარიშები"
        description="რომელი სერვისით მუშაობენ აგენტები."
        actions={
          <Button variant="outline" onClick={refresh} disabled={refreshing}>
            <RefreshCw className={`size-4 ${refreshing ? "animate-spin" : ""}`} /> ხელახლა შემოწმება
          </Button>
        }
      />
      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader className="flex flex-row items-center justify-between">
            <CardTitle>Claude Code CLI</CardTitle>
            <Badge variant="secondary">ძირითადი</Badge>
          </CardHeader>
          <CardContent className="space-y-4">
            {cli.isPending && <LoadingRows rows={3} />}
            {cli.isError && <ErrorBox error={cli.error} />}
            {cli.data && (
              <>
                <div className="space-y-1.5">
                  <Check ok={cli.data.installed} label={cli.data.installed ? "დაყენებულია" : "არ არის დაყენებული"} />
                  <Check
                    ok={cli.data.logged_in}
                    label={cli.data.logged_in ? "შესულია" : "არ არის შესული"}
                  />
                  <Check
                    ok={cli.data.status !== "limited"}
                    warn
                    label={
                      cli.data.status === "limited"
                        ? `ლიმიტი ამოიწურა — განახლდება ${cli.data.limit_reset_at ? new Date(cli.data.limit_reset_at).toLocaleString() : "მოგვიანებით"}`
                        : "ლიმიტი არ ამოწურულა"
                    }
                  />
                </div>
                <Hint s={cli.data} />
                {cli.data.error && <ErrorBox error={cli.data.error} />}
                <div className="divide-y border-t pt-2">
                  <Row k="ვერსია" v={cli.data.version} />
                  <Row k="შესვლის წესი" v={cli.data.auth_method} />
                  <Row k="პაკეტი" v={cli.data.subscription_type} />
                  <Row
                    k="შესვლა იწურება"
                    v={cli.data.login_expires_at && new Date(cli.data.login_expires_at).toLocaleDateString()}
                  />
                  <Row k="ერთდროული გაშვებები" v={cli.data.max_parallel_runs} />
                  <Row k="პროგრამის ფაილი" v={<span title={cli.data.path ?? ""}>{cli.data.path}</span>} />
                  <Row k="შემოწმდა" v={timeAgo(cli.data.checked_at)} />
                </div>
                <p className="text-xs text-muted-foreground">
                  Costs for this provider are shown as equivalent API cost (informational only).
                </p>
              </>
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="flex flex-row items-center justify-between">
            <CardTitle>Anthropic API</CardTitle>
            <Badge variant="outline">არასავალდებულო</Badge>
          </CardHeader>
          <CardContent className="space-y-3">
            {apiKey.data && (
              <Check
                ok={apiKey.data.configured}
                warn
                label={apiKey.data.configured ? "API გასაღები მითითებულია" : "API გასაღები არ არის (არასავალდებულო)"}
              />
            )}
            <p className="text-sm text-muted-foreground">
              ფასიანი API-სთვის ჩაწერე <code>ANTHROPIC_API_KEY</code> ფაილში <code>.env</code>.
              ის მხოლოდ ლიმიტის პაუზის დროს გამოიყენება, თუ ჩართავ.
            </p>
          </CardContent>
        </Card>
      </div>
    </>
  );
}
