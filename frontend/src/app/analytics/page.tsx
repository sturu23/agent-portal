import { ComingSoon, PageHeader } from "@/components/page";

export default function Page() {
  return (
    <>
      <PageHeader title="Analytics" />
      <ComingSoon phase={5} what="Efficiency analytics: tokens per task, cache hit rate, waste and router stats." />
    </>
  );
}
