import path from "node:path";

import { loadEnvConfig } from "@next/env";
import type { NextConfig } from "next";

// All config lives in the repo-root .env (shared with the backend).
// NEXT_PUBLIC_* values from it are inlined into the browser bundle.
loadEnvConfig(path.resolve(__dirname, ".."));

const nextConfig: NextConfig = {
  cacheComponents: true,
  partialPrefetching: true,
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
