import type { Metadata } from "next";
// Self-hosted at build time by next/font (no CDN requests at runtime).
import { Inter, JetBrains_Mono, Noto_Sans_Georgian } from "next/font/google";

import { Providers } from "@/components/providers";
import { Sidebar } from "@/components/sidebar";

import "./globals.css";

const inter = Inter({ variable: "--font-inter", subsets: ["latin", "latin-ext"], display: "swap" });
const georgian = Noto_Sans_Georgian({
  variable: "--font-georgian",
  subsets: ["georgian"],
  display: "swap",
});
const mono = JetBrains_Mono({ variable: "--font-jetbrains", subsets: ["latin"], display: "swap" });

// Applies the saved text size (Settings) before first paint, so nothing jumps.
const TEXT_SIZE_BOOT = `try{var s=localStorage.getItem("portal:text-size");if(s==="small"||s==="large")document.documentElement.dataset.textSize=s}catch(e){}`;

export const metadata: Metadata = {
  title: "Agent Portal",
  description: "Local AI software agency dashboard",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html
      lang="ka"
      suppressHydrationWarning
      className={`dark ${inter.variable} ${georgian.variable} ${mono.variable} h-full antialiased`}
    >
      <head>
        <script dangerouslySetInnerHTML={{ __html: TEXT_SIZE_BOOT }} />
      </head>
      <body className="h-full bg-background text-foreground">
        <Providers>
          <div className="flex h-screen overflow-hidden">
            <Sidebar />
            <main className="flex-1 overflow-y-auto">
              <div className="mx-auto max-w-[1280px] px-10 py-10">{children}</div>
            </main>
          </div>
        </Providers>
      </body>
    </html>
  );
}
