"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { api, type Usage, type UsageWindow } from "@/lib/api";
import { formatTokens, timeAgo } from "@/lib/format";
import { cn } from "@/lib/utils";

// Status palette (dataviz reference, dark-surface steps): good / warning / critical.
const GOOD = "#0aac23";
const WARNING = "#fbb315";
const CRITICAL = "#dc3c3d";
// Categorical slots 1 and 2 (dark steps) for portal vs. other use.
const PORTAL = "#338ced";
const OTHER = "#e76624";
const LINE = "#338ced";

export function usageColor(pct: number): string {
  return pct > 85 ? CRITICAL : pct >= 60 ? WARNING : GOOD;
}

function usageLevel(pct: number): string {
  return pct > 85 ? "critical" : pct >= 60 ? "high" : "ok";
}

// Georgian weekday abbreviations (Sunday first), independent of the browser's locale data.
const KA_DAYS = ["კვი", "ორშ", "სამ", "ოთხ", "ხუთ", "პარ", "შაბ"];

export function kaDay(d: Date): string {
  return KA_DAYS[d.getDay()];
}

function hhmm(d: Date): string {
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

/** "პარ 09:00": Georgian weekday + 24h local time. */
export function resetLabel(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const d = new Date(iso);
  return `${kaDay(d)} ${hhmm(d)}`;
}

export function useUsage() {
  return useQuery({ queryKey: ["usage"], queryFn: api.usage, refetchInterval: 60_000 });
}

function UsageBar({ label, w, large = false }: { label: string; w: UsageWindow; large?: boolean }) {
  const pct = typeof w.pct === "number" ? w.pct : null;
  const reset = resetLabel(w.resets_at);
  const pause = typeof w.pause_at_pct === "number" ? w.pause_at_pct : null;
  return (
    <div className="space-y-1">
      <div className="flex items-baseline justify-between gap-2">
        <span className={cn("text-muted-foreground", large && "text-sm")}>{label}</span>
        <span className={cn("font-mono text-foreground", large && "text-lg font-semibold")}>
          {pct === null ? "—" : `${Math.round(pct)}%`}
          {pct !== null && <span className="sr-only"> ({usageLevel(pct)})</span>}
        </span>
      </div>
      <div
        className={cn("relative w-full rounded-full bg-muted", large ? "h-3" : "h-1.5")}
        role="meter"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={pct ?? undefined}
        title={pause !== null ? `The worker pauses at ${pause}%` : undefined}
      >
        {pct !== null && (
          <div
            className="h-full rounded-full"
            style={{ width: `${Math.min(Math.max(pct, 0), 100)}%`, background: usageColor(pct) }}
          />
        )}
        {pause !== null && (
          <div
            className={cn("absolute top-1/2 w-0.5 -translate-y-1/2 rounded bg-foreground/80", large ? "h-5" : "h-3")}
            style={{ left: `calc(${pause}% - 1px)` }}
          />
        )}
      </div>
      <div className={cn("flex justify-between text-muted-foreground", large ? "text-xs" : "text-[11px]")}>
        <span>{reset ? `განახლდება: ${reset}` : "no usage reported yet"}</span>
        {large && pause !== null && <span>pause at {pause}%</span>}
      </div>
    </div>
  );
}

function Freshness({ u, long = false }: { u: Usage; long?: boolean }) {
  return (
    <p className="text-[11px] text-muted-foreground" title={u.freshness_note}>
      {u.checked_at ? `updated ${timeAgo(u.checked_at)}` : "not reported yet"}
      {long ? ` · ${u.freshness_note}` : " · last known value"}
    </p>
  );
}

/** Sidebar: both windows, the reset times, today's allowance, freshness. */
export function SidebarUsage() {
  const usage = useUsage();
  const u = usage.data;
  if (!u) return null;
  return (
    <div className="space-y-2">
      <UsageBar label="5 საათი" w={u.five_hour} />
      <UsageBar label="კვირა" w={u.seven_day} />
      <div
        className="flex items-center justify-between gap-2 text-muted-foreground"
        title={`Today's allowance: tokens used / allowed. ${u.allowance_note}`}
      >
        <span>Today</span>
        <span className="font-mono text-foreground">
          {formatTokens(u.allowance_used)} / {formatTokens(u.allowance_total)}
        </span>
      </div>
      <Freshness u={u} />
    </div>
  );
}

// --- Overview -------------------------------------------------------------------------------------

const W = 640;
const H = 200;
const PAD = { left: 36, right: 12, top: 12, bottom: 24 };
const DAY = 86_400_000;

/** `now`: when the data was fetched (keeps rendering pure). */
function WeekChart({ u, now }: { u: Usage; now: number }) {
  const [hover, setHover] = useState<number | null>(null);
  const from = now - 7 * DAY;
  const pts = u.history
    .filter((p) => typeof p.seven_day_pct === "number")
    .map((p) => ({ t: new Date(p.at).getTime(), v: p.seven_day_pct as number }));
  if (pts.length < 2) {
    return (
      <p className="rounded-md border border-dashed p-4 text-sm text-muted-foreground">
        The chart fills in as agent runs report usage ({pts.length} value{pts.length === 1 ? "" : "s"} so far).
      </p>
    );
  }
  const x = (t: number) => PAD.left + ((t - from) / (now - from)) * (W - PAD.left - PAD.right);
  const y = (v: number) => PAD.top + (1 - v / 100) * (H - PAD.top - PAD.bottom);
  const path = pts.map((p, i) => `${i ? "L" : "M"}${x(p.t).toFixed(1)},${y(p.v).toFixed(1)}`).join(" ");
  const pause = u.seven_day.pause_at_pct;
  const days = Array.from({ length: 8 }, (_, i) => from + i * DAY);
  const h = hover !== null ? pts[hover] : null;

  const onMove = (e: React.MouseEvent<SVGSVGElement>) => {
    const box = e.currentTarget.getBoundingClientRect();
    const t = from + ((((e.clientX - box.left) / box.width) * W - PAD.left) / (W - PAD.left - PAD.right)) * (now - from);
    let best = 0;
    pts.forEach((p, i) => {
      if (Math.abs(p.t - t) < Math.abs(pts[best].t - t)) best = i;
    });
    setHover(best);
  };

  return (
    <div className="relative">
      <svg
        viewBox={`0 0 ${W} ${H}`}
        className="w-full"
        role="img"
        aria-label="7-day usage % over the last week"
        onMouseMove={onMove}
        onMouseLeave={() => setHover(null)}
      >
        {[0, 25, 50, 75, 100].map((v) => (
          <g key={v}>
            <line x1={PAD.left} x2={W - PAD.right} y1={y(v)} y2={y(v)} stroke="#303030" strokeWidth={1} />
            <text x={PAD.left - 6} y={y(v) + 3} textAnchor="end" fontSize={10} fill="#9c9c9c">
              {v}%
            </text>
          </g>
        ))}
        {days.map((d) => (
          <text key={d} x={x(d)} y={H - 6} textAnchor="middle" fontSize={10} fill="#9c9c9c">
            {kaDay(new Date(d))}
          </text>
        ))}
        {typeof pause === "number" && (
          <g>
            <line
              x1={PAD.left}
              x2={W - PAD.right}
              y1={y(pause)}
              y2={y(pause)}
              stroke={CRITICAL}
              strokeWidth={1}
              strokeDasharray="4 3"
            />
            <text x={W - PAD.right} y={y(pause) - 4} textAnchor="end" fontSize={10} fill="#9c9c9c">
              pause {pause}%
            </text>
          </g>
        )}
        <path d={path} fill="none" stroke={LINE} strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" />
        {h && (
          <g>
            <line x1={x(h.t)} x2={x(h.t)} y1={PAD.top} y2={H - PAD.bottom} stroke="#474747" strokeWidth={1} />
            <circle cx={x(h.t)} cy={y(h.v)} r={4} fill={LINE} stroke="#191919" strokeWidth={2} />
          </g>
        )}
      </svg>
      {h && (
        <div
          className="pointer-events-none absolute top-0 rounded-md border bg-popover px-2 py-1 text-xs shadow"
          style={{ left: `${(x(h.t) / W) * 100}%`, transform: "translateX(-50%)" }}
        >
          <span className="font-mono">{Math.round(h.v)}%</span>{" "}
          <span className="text-muted-foreground">
            {kaDay(new Date(h.t))} {hhmm(new Date(h.t))}
          </span>
        </div>
      )}
    </div>
  );
}

function ShareBar({ u }: { u: Usage }) {
  const s = u.share;
  if (typeof s.portal_pct !== "number" || typeof s.other_pct !== "number") {
    return <p className="text-sm text-muted-foreground">Portal vs. other use: {s.note}.</p>;
  }
  const total = s.portal_pct + s.other_pct || 1;
  const parts = [
    { label: "Portal agents", value: s.portal_pct, color: PORTAL },
    { label: "My own Claude Code / claude.ai", value: s.other_pct, color: OTHER },
  ];
  return (
    <div className="space-y-2">
      <div className="flex h-3 w-full gap-0.5 overflow-hidden rounded-full bg-muted">
        {parts.map(
          (p) =>
            p.value > 0 && (
              <div
                key={p.label}
                style={{ width: `${(p.value / total) * 100}%`, background: p.color }}
                title={`${p.label}: ${p.value}%`}
              />
            ),
        )}
      </div>
      <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs">
        {parts.map((p) => (
          <span key={p.label} className="flex items-center gap-1.5">
            <span className="size-2.5 rounded-sm" style={{ background: p.color }} />
            <span className="text-muted-foreground">{p.label}</span>
            <span className="font-mono text-foreground">{p.value}%</span>
          </span>
        ))}
        <span className="text-muted-foreground">
          · {formatTokens(s.portal_tokens)} portal tokens this week · {s.note}
        </span>
      </div>
    </div>
  );
}

/** Overview: the bigger usage card. */
export function UsageCard() {
  const usage = useUsage();
  const u = usage.data;
  return (
    <Card className="mb-6">
      <CardHeader>
        <CardTitle>Claude Pro usage</CardTitle>
      </CardHeader>
      <CardContent className="space-y-5">
        {!u ? (
          <p className="text-sm text-muted-foreground">{usage.isError ? "Usage not available" : "Loading…"}</p>
        ) : (
          <>
            <div className="grid gap-6 sm:grid-cols-2">
              <UsageBar label="5 საათი" w={u.five_hour} large />
              <UsageBar label="კვირა" w={u.seven_day} large />
            </div>
            <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
              <span className="text-muted-foreground" title={u.allowance_note}>
                Today&apos;s allowance{u.allowance_paced ? " (follows the weekly limit)" : ""}
              </span>
              <span className="font-mono">
                {formatTokens(u.allowance_used)} / {formatTokens(u.allowance_total)}
              </span>
            </div>
            <section className="space-y-2">
              <h3 className="text-sm font-medium">7-day usage over the week</h3>
              <WeekChart u={u} now={usage.dataUpdatedAt} />
            </section>
            <section className="space-y-2">
              <h3 className="text-sm font-medium">Where this week&apos;s usage came from</h3>
              <ShareBar u={u} />
            </section>
            <Freshness u={u} long />
          </>
        )}
      </CardContent>
    </Card>
  );
}
