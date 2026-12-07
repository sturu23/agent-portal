"use client";

import { ChevronDown, ChevronRight } from "lucide-react";
import { useMemo, useState } from "react";

import { cn } from "@/lib/utils";

type FileDiff = { path: string; lines: string[]; added: number; removed: number };

/** Split a unified `git diff` into files. */
export function parseDiff(diff: string): FileDiff[] {
  const files: FileDiff[] = [];
  let cur: FileDiff | null = null;
  for (const line of diff.split("\n")) {
    const m = line.match(/^diff --git a\/(.+?) b\/(.+)$/);
    if (m) {
      cur = { path: m[2], lines: [], added: 0, removed: 0 };
      files.push(cur);
      continue;
    }
    if (!cur) continue;
    if (line.startsWith("index ") || line.startsWith("--- ") || line.startsWith("+++ ")) continue;
    if (line.startsWith("+")) cur.added++;
    else if (line.startsWith("-")) cur.removed++;
    cur.lines.push(line);
  }
  return files;
}

function FileBlock({ f, open: initiallyOpen }: { f: FileDiff; open: boolean }) {
  const [open, setOpen] = useState(initiallyOpen);
  return (
    <div className="border-b last:border-b-0">
      <button
        type="button"
        onClick={() => setOpen(!open)}
        className="flex w-full items-center gap-2 px-4 py-2.5 text-left font-mono text-xs hover:bg-accent/40"
      >
        {open ? <ChevronDown className="size-3.5" /> : <ChevronRight className="size-3.5" />}
        <span className="min-w-0 flex-1 truncate">{f.path}</span>
        <span className="text-emerald-400">+{f.added}</span>
        <span className="text-red-400">−{f.removed}</span>
      </button>
      {open && (
        <pre className="whitespace-pre-wrap break-words bg-black/20 py-2 font-mono text-xs leading-normal">
          {f.lines.map((line, i) => (
            <div
              key={i}
              className={cn(
                "px-4",
                line.startsWith("+") && "bg-emerald-500/10 text-emerald-300",
                line.startsWith("-") && "bg-red-500/10 text-red-300",
                line.startsWith("@@") && "text-sky-400",
              )}
            >
              {line || " "}
            </div>
          ))}
        </pre>
      )}
    </div>
  );
}

/** File-by-file diff viewer (files collapsible; small diffs open by default). */
export function DiffView({ diff, className }: { diff: string; className?: string }) {
  const files = useMemo(() => parseDiff(diff), [diff]);
  if (!files.length) return <p className="px-3 py-2 text-xs text-muted-foreground">ცვლილებები არ არის.</p>;
  const openAll = files.length <= 3;
  return (
    <div className={cn("rounded-md border", className)}>
      {files.map((f) => (
        <FileBlock key={f.path} f={f} open={openAll} />
      ))}
    </div>
  );
}
