import type { ReactNode } from "react";
import { Outlet, useMatch } from "react-router-dom";
import { ToastRegion } from "@/components/common/ToastRegion";
import { Sidebar } from "@/components/layout/Sidebar";
import { cn } from "@/lib/utils";

export function AppLayout({ children }: { children?: ReactNode }) {
  const isStudioRoute = Boolean(useMatch("/job/:jobId"));

  return (
    <div
      className={cn(
        "flex flex-col overflow-x-hidden bg-bg text-fg md:flex-row",
        isStudioRoute ? "h-dvh overflow-hidden" : "min-h-dvh",
      )}
    >
      <Sidebar compact={isStudioRoute} />

      <main
        className={cn(
          "flex min-w-0 flex-1 flex-col bg-bg",
          isStudioRoute
            ? "min-h-0 overflow-hidden"
            : "overflow-y-auto px-4 py-4 sm:px-6 sm:py-5 lg:px-8 custom-scrollbar",
        )}
      >
        {children ?? <Outlet />}
      </main>

      <ToastRegion />
    </div>
  );
}
