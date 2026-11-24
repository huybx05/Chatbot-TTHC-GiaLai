import { lazy, Suspense, useEffect, useState, type ReactNode } from "react";
import PresenceHeartbeat from "./components/PresenceHeartbeat";
import { Navigate, Route, Routes, useLocation } from "react-router-dom";

import { logout, restoreSession, type AuthResponse } from "./api/auth";
import AdminLayout from "./components/layout/AdminLayout.tsx";
import ClientLayout from "./components/layout/ClientLayout.tsx";
import AdminLoginPage from "./pages/admin/AdminLoginPage.tsx";
import ChatPage from "./pages/client/ChatPage.tsx";

// Các trang admin tải theo nhu cầu. GraphPage kéo theo thư viện đồ thị nặng,
// nên không được nằm trong bundle mở trang Tổng quan.
const ConversationsPage = lazy(() => import("./pages/admin/ConversationsPage"));
const CostsPage = lazy(() => import("./pages/admin/CostsPage"));
const DataAndChunkPage = lazy(() => import("./pages/admin/DataAndChunkPage"));
const FaqPage = lazy(() => import("./pages/admin/FaqPage"));
const GraphPage = lazy(() => import("./pages/admin/GraphPage"));
const OverviewPage = lazy(() => import("./pages/admin/OverviewPage"));
const RagPlaygroundPage = lazy(() => import("./pages/admin/RagPlaygroundPage"));
const UsersPage = lazy(() => import("./pages/admin/UsersPage"));

function AdminAuthLoading() {
  return (
    <div className="flex min-h-screen items-center justify-center bg-main-bg text-sm font-semibold text-text-secondary">
      Đang khôi phục phiên đăng nhập…
    </div>
  );
}

function PageFallback() {
  return (
    <div className="flex min-h-[40vh] items-center justify-center text-sm font-semibold text-text-secondary">
      Đang tải trang…
    </div>
  );
}

function LazyPage({ children }: { children: ReactNode }) {
  return <Suspense fallback={<PageFallback />}>{children}</Suspense>;
}

/**
 * Hai giao diện dùng chung một app:
 *   /      → giao diện người dân
 *   /admin → monitoring nội bộ
 */
export default function App() {
  const location = useLocation();
  const isAdminRoute = location.pathname.startsWith("/admin");
  const [adminSession, setAdminSession] = useState<AuthResponse | null>(null);
  const [adminAuthRestoring, setAdminAuthRestoring] = useState(isAdminRoute);

  useEffect(() => {
    if (!isAdminRoute) {
      setAdminAuthRestoring(false);
      return;
    }

    let mounted = true;
    setAdminAuthRestoring(true);

    restoreSession()
      .then((session) => {
        if (!mounted) return;

        if (session.user.role !== "admin") {
          // Refresh cookie là của client: không tự đăng xuất client,
          // chỉ không mở được khu vực admin.
          setAdminSession(null);
          return;
        }

        setAdminSession(session);
      })
      .catch(() => {
        if (mounted) setAdminSession(null);
      })
      .finally(() => {
        if (mounted) setAdminAuthRestoring(false);
      });

    return () => {
      mounted = false;
    };
  }, [isAdminRoute]);

  function handleAdminLogin(session: AuthResponse) {
    setAdminSession(session);
  }

  function handleAdminLogout() {
    setAdminSession(null);
    void logout();
  }

  function handleAdminUserUpdated(user: AuthResponse["user"]) {
    setAdminSession((previous) => (previous ? { ...previous, user } : previous));
  }

  return (
    <>
      <PresenceHeartbeat />
      <Routes>
      <Route element={<ClientLayout />}>
        <Route path="/" element={<ChatPage />} />
      </Route>

      <Route
        path="/admin"
        element={
          adminAuthRestoring ? (
            <AdminAuthLoading />
          ) : adminSession ? (
            <AdminLayout
              user={adminSession.user}
              onUserUpdated={handleAdminUserUpdated}
              onLogout={handleAdminLogout}
            />
          ) : (
            <AdminLoginPage onLogin={handleAdminLogin} />
          )
        }
      >
        <Route index element={<LazyPage><OverviewPage /></LazyPage>} />
        <Route path="data" element={<LazyPage><DataAndChunkPage /></LazyPage>} />
        <Route path="faq" element={<LazyPage><FaqPage /></LazyPage>} />
        <Route path="graph" element={<LazyPage><GraphPage /></LazyPage>} />
        <Route path="retrieval" element={<LazyPage><RagPlaygroundPage /></LazyPage>} />
        <Route path="conversations" element={<LazyPage><ConversationsPage /></LazyPage>} />
        <Route path="costs" element={<LazyPage><CostsPage /></LazyPage>} />
        <Route path="users" element={<LazyPage><UsersPage /></LazyPage>} />

        <Route path="data-quality" element={<Navigate to="/admin/data" replace />} />
        <Route path="pipeline" element={<Navigate to="/admin" replace />} />
        <Route path="qa" element={<Navigate to="/admin/faq" replace />} />
        <Route path="rag" element={<Navigate to="/admin" replace />} />
        <Route path="logs" element={<Navigate to="/admin" replace />} />
        <Route path="settings" element={<Navigate to="/admin" replace />} />
        <Route path="operations" element={<Navigate to="/admin" replace />} />
      </Route>

        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </>
  );
}
