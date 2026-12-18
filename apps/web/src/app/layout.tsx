import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Multi-Agent Invoice Auditor | Enterprise AP Governance",
  description:
    "Stateful LangGraph invoice auditing with deterministic math, 3-way PO matching, Policy RAG, RBAC/SoD, and HITL controls.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
