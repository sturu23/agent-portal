/** Georgian names for the codes the API sends (statuses, kinds, risks, priorities). */
const KA: Record<string, string> = {
  // tasks
  backlog: "რიგის გარეთ",
  ready: "მზადაა",
  in_progress: "მუშავდება",
  checks: "ტესტები",
  review: "კოდის შემოწმება",
  reviewing: "კოდის შემოწმება",
  awaiting_approval: "ელის დასტურს",
  done: "დასრულდა",
  blocked: "გაჭედილია",
  failed: "ჩავარდა",
  cancelled: "გაუქმდა",
  // plans, approvals, runs
  planning: "იგეგმება",
  pending: "ელოდება",
  pending_approval: "ელის დასტურს",
  approved: "დამტკიცდა",
  rejected: "უარყოფილია",
  smoke: "აპი მოწმდება",
  verifying: "მიზანი მოწმდება",
  completed: "შესრულდა",
  needs_input: "შენი პასუხი სჭირდება",
  queued: "რიგშია",
  running: "მიმდინარეობს",
  succeeded: "წარმატებით",
  timeout: "დრო ამოიწურა",
  limit: "ლიმიტი ამოიწურა",
  merge: "შეერთება",
  // quick changes
  developing: "იწერება",
  merging: "ერთდება",
  merged: "შეერთდა",
  converted: "გეგმად გადაკეთდა",
  // run kinds
  dev: "დეველოპერი",
  plan: "დაგეგმვა",
  helper: "შეფასება",
  security: "უსაფრთხოება",
  qa: "ტესტირება",
  triage: "გაჭედილის გარჩევა",
  verify: "მიზნის შემოწმება",
  demo: "დემო",
  // risk, priority, project and CLI state
  low: "დაბალი",
  medium: "საშუალო",
  high: "მაღალი",
  critical: "კრიტიკული",
  active: "აქტიური",
  paused: "შეჩერებული",
  archived: "არქივში",
  error: "შეცდომა",
  unknown: "უცნობია",
  limited: "ლიმიტი",
  not_logged_in: "არ არის შესული",
  not_installed: "არ არის დაყენებული",
  // agents
  cto: "CTO",
  backend_dev: "ბექენდ დეველოპერი",
  frontend_dev: "ფრონტენდ დეველოპერი",
  reviewer: "კოდის შემმოწმებელი",
  system: "სისტემა",
};

export function ka(code: string | null | undefined): string {
  if (!code) return "—";
  return KA[code] ?? code.replaceAll("_", " ");
}
