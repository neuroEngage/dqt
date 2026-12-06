import React, { createContext, useContext, useState } from "react";
import type { components } from "../api/schema";

export type ConnectionView = components["schemas"]["ConnectionView"];

interface WorkbenchContextValue {
  activeConnection: ConnectionView | null;
  setActiveConnection: (conn: ConnectionView | null) => void;
}

const WorkbenchContext = createContext<WorkbenchContextValue | null>(null);

export function WorkbenchProvider({ children }: { children: React.ReactNode }) {
  const [activeConnection, setActiveConnection] =
    useState<ConnectionView | null>(null);

  return (
    <WorkbenchContext.Provider
      value={{ activeConnection, setActiveConnection }}
    >
      {children}
    </WorkbenchContext.Provider>
  );
}

export function useWorkbench(): WorkbenchContextValue {
  const ctx = useContext(WorkbenchContext);
  if (!ctx) {
    throw new Error("useWorkbench must be used within WorkbenchProvider");
  }
  return ctx;
}
