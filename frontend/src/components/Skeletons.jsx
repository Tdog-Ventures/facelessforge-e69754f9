import React from "react";

// Layout-shaped loading skeletons: first paint shows the page's shape
// instead of a blank screen, and content swaps in without layout shift.
const pulse = "animate-pulse bg-[var(--ff-text-dim)]/25 rounded";

export function AppShellSkeleton() {
  return (
    <div className="min-h-screen bg-[var(--ff-bg)] flex" aria-busy="true" aria-label="Loading">
      <div className="hidden md:flex w-60 shrink-0 flex-col gap-3 border-r border-[var(--ff-border)] p-5">
        <div className={`${pulse} h-8 w-32`} />
        <div className={`${pulse} h-4 w-40 mt-6`} />
        <div className={`${pulse} h-4 w-36`} />
        <div className={`${pulse} h-4 w-44`} />
        <div className={`${pulse} h-4 w-32`} />
      </div>
      <div className="flex-1 p-6 md:p-8 space-y-6">
        <div className={`${pulse} h-7 w-56`} />
        <div className="grid grid-cols-2 xl:grid-cols-4 gap-4">
          <div className={`${pulse} h-24`} /><div className={`${pulse} h-24`} />
          <div className={`${pulse} h-24`} /><div className={`${pulse} h-24`} />
        </div>
        <div className={`${pulse} h-40`} />
        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4">
          <div className={`${pulse} h-32`} /><div className={`${pulse} h-32`} /><div className={`${pulse} h-32`} />
        </div>
      </div>
    </div>
  );
}

export function DashboardSkeleton() {
  return (
    <div className="space-y-6" aria-busy="true" aria-label="Loading dashboard">
      <div className="grid grid-cols-2 xl:grid-cols-4 gap-4">
        <div className={`${pulse} h-24`} /><div className={`${pulse} h-24`} />
        <div className={`${pulse} h-24`} /><div className={`${pulse} h-24`} />
      </div>
      <div className={`${pulse} h-40`} />
      <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4">
        <div className={`${pulse} h-32`} /><div className={`${pulse} h-32`} /><div className={`${pulse} h-32`} />
      </div>
    </div>
  );
}

export function ProjectSkeleton() {
  return (
    <div className="p-6 md:p-8 space-y-6" aria-busy="true" aria-label="Loading project">
      <div className={`${pulse} h-8 w-72`} />
      <div className={`${pulse} h-4 w-48`} />
      <div className="flex gap-3">
        <div className={`${pulse} h-9 w-28`} /><div className={`${pulse} h-9 w-28`} /><div className={`${pulse} h-9 w-28`} />
      </div>
      <div className={`${pulse} h-36`} />
      <div className={`${pulse} h-48`} />
      <div className={`${pulse} h-32`} />
    </div>
  );
}

export function ProjectsSkeleton() {
  return (
    <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4" aria-busy="true" aria-label="Loading projects">
      {[0,1,2,3,4,5].map((i) => (
        <div key={i} className={`${pulse} h-40`} />
      ))}
    </div>
  );
}
