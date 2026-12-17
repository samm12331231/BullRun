import "./globals.css";
import type { ReactNode } from "react";
export const metadata = {
  title: "BullRun • Risk terminal",
  description: "Historical multi-asset replay and options risk evidence",
};
export default function Layout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
