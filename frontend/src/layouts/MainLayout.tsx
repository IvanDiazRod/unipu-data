import { Outlet } from "react-router";
import Header from "../components/navigation/Header";

function MainLayout() {
  return (
    <div className="flex min-h-screen flex-col bg-canvas text-ink font-sans">

      <Header />

      {/* Main content */}
      <main className="mx-auto w-full max-w-7xl flex-1 px-4 py-8 sm:px-6 lg:px-8">
        <Outlet />
      </main>

      {/* Footer */}
      <footer className="border-t border-border bg-surface">
        <div className="mx-auto max-w-7xl px-4 py-6 text-sm text-muted sm:px-6 lg:px-8">
          © {new Date().getFullYear()} UNIPU Data · University of Pula
        </div>
      </footer>

    </div>
  );
}

export default MainLayout;