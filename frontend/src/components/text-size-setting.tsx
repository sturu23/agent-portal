"use client";

import { useSyncExternalStore } from "react";

import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { cn } from "@/lib/utils";

export type TextSize = "small" | "normal" | "large";
const KEY = "portal:text-size";
const OPTIONS: { value: TextSize; label: string; px: number }[] = [
  { value: "small", label: "პატარა", px: 14 },
  { value: "normal", label: "ჩვეულებრივი", px: 16 },
  { value: "large", label: "დიდი", px: 18 },
];
const listeners = new Set<() => void>();

function read(): TextSize {
  const v = document.documentElement.dataset.textSize;
  return v === "small" || v === "large" ? v : "normal";
}

/** Scales the whole UI (all sizes are rem) via the root font size; saved in localStorage. */
export function setTextSize(size: TextSize) {
  const root = document.documentElement;
  if (size === "normal") delete root.dataset.textSize;
  else root.dataset.textSize = size;
  try {
    localStorage.setItem(KEY, size);
  } catch {
    // private mode: applies for this session only
  }
  listeners.forEach((l) => l());
}

function useTextSize(): TextSize {
  return useSyncExternalStore(
    (l) => {
      listeners.add(l);
      return () => listeners.delete(l);
    },
    read,
    () => "normal",
  );
}

export function TextSizeSetting() {
  const current = useTextSize();
  return (
    <Card>
      <CardHeader>
        <CardTitle>ტექსტის ზომა</CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        <div className="inline-flex rounded-lg border p-1" role="radiogroup" aria-label="ტექსტის ზომა">
          {OPTIONS.map((o) => (
            <button
              key={o.value}
              type="button"
              role="radio"
              aria-checked={current === o.value}
              onClick={() => setTextSize(o.value)}
              className={cn(
                "h-10 rounded-md px-4 transition-colors",
                current === o.value ? "bg-accent font-semibold" : "text-muted-foreground hover:text-foreground",
              )}
              style={{ fontSize: `${o.px}px` }}
            >
              {o.label}
            </button>
          ))}
        </div>
        <p className="text-sm text-muted-foreground">
          ცვლის მთელი ინტერფეისის ზომას. ინახება მხოლოდ ამ ბრაუზერში.
        </p>
      </CardContent>
    </Card>
  );
}
