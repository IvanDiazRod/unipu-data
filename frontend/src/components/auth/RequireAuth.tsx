
import { Navigate, Outlet, useLocation } from "react-router";

import Card from "../ui/Card";
import { useAuth } from "../../hooks/useAuth";

function RequireAuth() {
  const {
    isAuthenticated,
    isLoading,
    error,
    refreshUser,
  } = useAuth();

  const location = useLocation();

  const returnTo = [
    location.pathname,
    location.search,
    location.hash,
  ].join("");

  if (isLoading) {
    return (
      <section className="flex min-h-[50vh] items-center justify-center">
        <Card className="flex w-full max-w-md flex-col items-center justify-center text-center">

          <div
            className="size-8 animate-spin rounded-full border-4 border-brand-100 border-t-brand-600"
            aria-hidden="true"
          />

          <p role="status" className="mt-4 font-medium">
            Checking your session...
          </p>

          <p className="mt-2 text-sm text-muted">
            Verifying your access to this page.
          </p>

        </Card>
      </section>
    );
  }

  if (isAuthenticated) {
    return <Outlet />;
  }

  if (error) {
    return (
      <section className="flex min-h-[50vh] items-center justify-center">
        <Card className="w-full max-w-md text-center">

          <h1 className="text-xl font-bold">
            Unable to verify your session
          </h1>

          <p role="alert" className="mt-3 text-sm leading-6 text-muted">
            {error}
          </p>

          <button
            type="button"
            onClick={() => void refreshUser()}
            className="mt-6 rounded-lg bg-brand-600 px-5 py-3 text-sm font-semibold text-white transition-colors hover:bg-brand-700"
          >
            Try again
          </button>

        </Card>
      </section>
    );
  }

  return (
    <Navigate
      to={`/login?next=${encodeURIComponent(returnTo)}`}
      replace
    />
  );
}

export default RequireAuth;