import { ComingSoon, PageHeader } from "@/components/page";

export default function Page() {
  return (
    <>
      <PageHeader title="Tasks" />
      <ComingSoon phase={2} what="Task list with status, assigned agent, model badge and run traces." />
    </>
  );
}
