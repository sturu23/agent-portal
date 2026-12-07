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

/** "გაჩერება და ხელახლა ცდა შენიშვნით": stops the running run (its work is kept on the branch)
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
          ? "ჩერდება; დეველოპერი შენი შენიშვნით ხელახლა ცდის"
          : "შენი შენიშვნით ხელახლა ჩადგა რიგში",
      );
      setOpen(false);
      setNote("");
    },
    onError: (e) => toast.error(e.message),
  });
  return (
    <>
      <Button variant="outline" size={size} onClick={() => setOpen(true)}>
        <RotateCcw className="size-4" /> გაჩერება და ხელახლა ცდა შენიშვნით
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>ხელახლა ცდა შენიშვნით</DialogTitle>
            <DialogDescription>
              მიმდინარე გაშვება ჩერდება, ნამუშევარი ტასკის ბრენჩზე რჩება. დეველოპერი
              ხელახლა ეშვება და პირველ რიგში შენს შენიშვნას ასწორებს.
            </DialogDescription>
          </DialogHeader>
          <Textarea
            autoFocus
            rows={4}
            value={note}
            placeholder="მაგ. API-ს ნუ შეეხები; მხოლოდ ღილაკის წარწერა შეცვალე."
            onChange={(e) => setNote(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && note.trim()) retry.mutate();
            }}
          />
          <DialogFooter>
            <Button variant="outline" onClick={() => setOpen(false)}>
              გაუქმება
            </Button>
            <Button disabled={!note.trim() || retry.isPending} onClick={() => retry.mutate()}>
              ხელახლა ცდა
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
