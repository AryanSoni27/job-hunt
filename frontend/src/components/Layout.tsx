import {
  Activity, BarChart3, Briefcase, Building2, ClipboardList, History, LayoutDashboard, Menu, Network, Settings, Sparkles, Star,
} from "lucide-react";
import { useState } from "react";
import { NavLink, Outlet } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet";
import { cn } from "@/lib/utils";

const NAV = [
  { to: "/", label: "Overview", icon: LayoutDashboard, end: true },
  { to: "/jobs/new", label: "New Jobs", icon: Sparkles },
  { to: "/jobs", label: "All Jobs", icon: Briefcase, end: true },
  { to: "/matches", label: "Best Matches", icon: Star },
  { to: "/companies", label: "Companies", icon: Building2 },
  { to: "/providers", label: "ATS Providers", icon: Network },
  { to: "/applications", label: "Applications", icon: ClipboardList },
  { to: "/history", label: "Job History", icon: History },
  { to: "/analytics", label: "Analytics", icon: BarChart3 },
  { to: "/settings", label: "Settings", icon: Settings },
] as const;

function NavItems({ onNavigate }: { onNavigate?: () => void }) {
  return (
    <nav aria-label="Main" className="flex flex-col gap-0.5 px-2">
      {NAV.map(({ to, label, icon: Icon, ...rest }) => (
        <NavLink
          key={to}
          to={to}
          end={"end" in rest ? rest.end : false}
          onClick={onNavigate}
          className={({ isActive }) =>
            cn(
              "flex items-center gap-2.5 rounded-md px-2.5 py-1.5 text-sm transition-colors",
              isActive ? "bg-white/12 font-medium text-white" : "text-sidebar-foreground/80 hover:bg-white/6 hover:text-white",
            )
          }
        >
          <Icon className="size-4 shrink-0" aria-hidden />
          {label}
        </NavLink>
      ))}
    </nav>
  );
}

function Brand() {
  return (
    <div className="flex items-center gap-2 px-4 py-4 text-white">
      <div className="flex size-7 items-center justify-center rounded-md bg-primary">
        <Activity className="size-4" aria-hidden />
      </div>
      <div className="leading-tight">
        <div className="text-sm font-semibold">Job Engine</div>
        <div className="text-[11px] text-sidebar-foreground/60">Local discovery &amp; matching</div>
      </div>
    </div>
  );
}

export function Layout() {
  const [open, setOpen] = useState(false);
  return (
    <div className="min-h-screen">
      <aside className="fixed inset-y-0 left-0 z-30 hidden w-56 flex-col bg-sidebar lg:flex">
        <Brand />
        <NavItems />
      </aside>
      <Sheet open={open} onOpenChange={setOpen}>
        <SheetContent side="left" className="bg-sidebar">
          <SheetTitle className="sr-only">Navigation</SheetTitle>
          <SheetDescription className="sr-only">Dashboard pages</SheetDescription>
          <Brand />
          <NavItems onNavigate={() => setOpen(false)} />
        </SheetContent>
      </Sheet>
      <div className="lg:pl-56">
        <header className="sticky top-0 z-20 flex h-12 items-center gap-2 border-b bg-background/90 px-4 backdrop-blur lg:hidden">
          <Button variant="ghost" size="icon" aria-label="Open navigation" onClick={() => setOpen(true)}>
            <Menu />
          </Button>
          <span className="text-sm font-semibold">Job Engine</span>
        </header>
        <main className="mx-auto w-full max-w-[1400px] px-4 py-5 sm:px-6">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
