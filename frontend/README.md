# Agent Portal — frontend

Next.js (App Router) + Tailwind + shadcn/ui (Base UI), dark theme. Config comes from the
repo-root `.env` (loaded in `next.config.ts`).

- `npm run dev` — dev server (use `scripts/portal.ps1 start` from the repo root for everything)
- `npm run gen:api` — regenerate `src/lib/api-types.ts` from the FastAPI schema
- `npm run lint` / `npm run typecheck` / `npm run build`
