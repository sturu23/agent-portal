"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { RotateCcw } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Textarea } from "@/components/ui/textarea";
import { api } from "@/lib/api";

/** "Stop and retry with my note": stops the running run (its work is kept on the branch)
 * and runs the developer again with the note as feedback. */
export function RetryNoteButton({
  taskId,
  size = "default",
}: {
  taskId: number;
  size?: "default" | "sm";
}) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [note, setNote] = useState("");
  const retry = useMutation({
    mutationFn: () => api.tasks.retry(taskId, note),
    onSuccess: (r) => {
      qc.invalidateQueries({ queryKey: ["tasks"] });
      toast.success(
        r.result === "stopping"
          ? "Stopping the run; the developer retries with your note"
          : "Queued again with your note",
      );
      setOpen(false);
      setNote("");
    },
    onError: (e) => toast.error(e.message),
  });
  return (
    <>
      <Button variant="outline" size={size} onClick={() => setOpen(true)}>
        <RotateCcw className="size-4" /> Stop and retry with my note
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Stop and retry with a note</DialogTitle>
            <DialogDescription>
              The current run stops and its work stays on the task branch. The developer then runs
              again with your note as the first thing to fix.
            </DialogDescription>
          </DialogHeader>
          <Textarea
            autoFocus
            rows={4}
            value={note}
            placeholder="e.g. Don't touch the API; only change the button label."
            onChange={(e) => setNote(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && note.trim()) retry.mutate();
            }}
          />
          <DialogFooter>
            <Button variant="outline" onClick={() => setOpen(false)}>
              Cancel
            </Button>
            <Button disabled={!note.trim() || retry.isPending} onClick={() => retry.mutate()}>
              Stop and retry
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
