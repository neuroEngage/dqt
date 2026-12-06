import { Navigate, Outlet, Route, Routes, useLocation } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { BrowserRouter } from "react-router-dom";
import { AuthProvider, useAuth } from "./context/AuthContext";
import { ToastProvider } from "./context/ToastContext";
import { WorkbenchProvider } from "./context/WorkbenchContext";
import { AppShell } from "./components/AppShell";
import {
  ForbiddenScreen,
  LoadingState,
  NotFoundScreen,
} from "./components/States";
import { LoginPage } from "./pages/LoginPage";
import { ConnectPage } from "./pages/ConnectPage";
import { DiscoverPage } from "./pages/DiscoverPage";
import { PlaceholderPage } from "./pages/PlaceholderPage";

function RequireAuth() {
  const { isAuthenticated, isLoading } = useAuth();
  const location = useLocation();

  if (isLoading) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-slate-50 p-6">
        <LoadingState label="Checking session..." />
      </div>
    );
  }

  if (!isAuthenticated) {
    return <Navigate to="/login" replace state={{ from: location }} />;
  }

  return <Outlet />;
}

export function AppRoutes() {
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route element={<RequireAuth />}>
        <Route element={<AppShell />}>
          <Route index element={<Navigate to="/connect" replace />} />
          <Route path="/connect" element={<ConnectPage />} />
          <Route path="/discover" element={<DiscoverPage />} />
          <Route
            path="/profile"
            element={
              <PlaceholderPage
                step="Profile"
                description="Column statistics, semantic types, disguised nulls, and distribution histograms."
              />
            }
          />
          <Route
            path="/assess"
            element={
              <PlaceholderPage
                step="Assess"
                description="Run built-in and custom data quality rules and compute dimension scores."
              />
            }
          />
          <Route
            path="/investigate"
            element={
              <PlaceholderPage
                step="Investigate"
                description="Inspect failing rows, filter by failure reason, and record dispositions."
              />
            }
          />
          <Route
            path="/fix"
            element={
              <PlaceholderPage
                step="Fix"
                description="Preview deterministic remediation recipes and submit fix plans for approval."
              />
            }
          />
          <Route
            path="/compare"
            element={
              <PlaceholderPage
                step="Compare"
                description="Compare quality scores, metrics, and histograms across dataset versions."
              />
            }
          />
          <Route
            path="/report"
            element={
              <PlaceholderPage
                step="Report"
                description="Generate and export deterministic HTML, PDF, and CSV quality reports."
              />
            }
          />
          <Route path="/403" element={<ForbiddenScreen />} />
          <Route path="*" element={<NotFoundScreen />} />
        </Route>
      </Route>
    </Routes>
  );
}

const defaultQueryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: 1,
      refetchOnWindowFocus: false,
    },
  },
});

export function App() {
  return (
    <QueryClientProvider client={defaultQueryClient}>
      <BrowserRouter>
        <ToastProvider>
          <AuthProvider>
            <WorkbenchProvider>
              <AppRoutes />
            </WorkbenchProvider>
          </AuthProvider>
        </ToastProvider>
      </BrowserRouter>
    </QueryClientProvider>
  );
}

export default App;
