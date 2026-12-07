"use client";

import { ArrowLeft } from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { Suspense } from "react";

import { DemoDetail } from "@/components/demo-view";
import { LoadingRows } from "@/components/page";

function DemoPageInner() {
  const id = Number(useParams<{ id: string }>().id);
  return <DemoDetail id={id} />;
}

// useParams() is request-time data; with cacheComponents it must sit under Suspense.
export default function DemoPage() {
  return (
    <>
      <Link href="/demos" className="mb-3 inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground">
        <ArrowLeft className="size-4" /> დემოები
      </Link>
      <Suspense fallback={<LoadingRows rows={4} />}>
        <DemoPageInner />
      </Suspense>
    </>
  );
}
