"use client";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { Toaster } from "@/components/ui/sonner";
import { connectLiveEvents } from "@/lib/live-events";

export function Providers({ children }: { children: React.ReactNode }) {
  const [client] = useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: { staleTime: 5_000, retry: 1, refetchOnWindowFocus: false },
        },
      }),
  );
  useEffect(() => connectLiveEvents(client), [client]);
  return (
    <QueryClientProvider client={client}>
      {children}
      <Toaster theme="dark" richColors position="bottom-right" />
    </QueryClientProvider>
  );
}
