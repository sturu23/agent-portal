import { ComingSoon, PageHeader } from "@/components/page";

export default function Page() {
  return (
    <>
      <PageHeader title="Knowledge" />
      <ComingSoon phase={4} what="Knowledge base, decision log and agent lessons." />
    </>
  );
}
