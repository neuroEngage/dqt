import { render } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { ToastProvider } from "../context/ToastContext";
import { AuthProvider } from "../context/AuthContext";
import { WorkbenchProvider, type ConnectionView } from "../context/WorkbenchContext";
import { AppRoutes } from "../App";
import { useEffect } from "react";
import { useWorkbench } from "../context/WorkbenchContext";

function InitialConnectionSetter({
  connection,
}: {
  connection?: ConnectionView | null;
}) {
  const { setActiveConnection } = useWorkbench();
  useEffect(() => {
    if (connection !== undefined) {
      setActiveConnection(connection);
    }
  }, [connection, setActiveConnection]);
  return null;
}

export function renderApp(options?: {
  initialEntries?: string[];
  initialConnection?: ConnectionView | null;
}) {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  });

  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={options?.initialEntries ?? ["/connect"]}>
        <ToastProvider>
          <AuthProvider>
            <WorkbenchProvider>
              <InitialConnectionSetter
                connection={options?.initialConnection}
              />
              <AppRoutes />
            </WorkbenchProvider>
          </AuthProvider>
        </ToastProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}
