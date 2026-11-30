import { ComingSoon, PageHeader } from "@/components/page";

export default function Page() {
  return (
    <>
      <PageHeader title="Approvals" />
      <ComingSoon phase={3} what="Queue of plans, merges and costly runs waiting for your decision." />
    </>
  );
}
