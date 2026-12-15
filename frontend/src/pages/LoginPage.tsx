
import { Navigate, useSearchParams } from "react-router";

import Card from "../components/ui/Card";
import { useAuth } from "../hooks/useAuth";

const loginErrorMessages: Record<string, string> = {
  access_denied:
    "Google sign-in was cancelled or denied.",
};

function getSafeNextPath(value: string | null): string {
  const fallback = "/datasets";

  if (
    !value ||
    !value.startsWith("/") ||
    value.startsWith("//") ||
    value.includes("\\")
  ) {
    return fallback;
  }

  try {
    const target = new URL(value, window.location.origin);

    if (target.origin !== window.location.origin) {
      return fallback;
    }

    if (
      target.pathname === "/login" ||
      target.pathname.startsWith("/login/")
    ) {
      return fallback;
    }

    return `${target.pathname}${target.search}${target.hash}`;
  } catch {
    return fallback;
  }
}

function LoginPage() {
  const [searchParams] = useSearchParams();

  const {
    isAuthenticated,
    isLoading,
    error,
    signIn,
  } = useAuth();

  const errorCode = searchParams.get("error");
  const nextPath = getSafeNextPath(searchParams.get("next"));

  const errorMessage = errorCode
    ? loginErrorMessages[errorCode] ??
      "We could not complete your sign-in. Please try again."
    : null;

  if (isLoading) {
    return (
      <Card className="mx-auto flex min-h-64 max-w-lg flex-col items-center justify-center text-center">

        <div
          className="size-8 animate-spin rounded-full border-4 border-brand-100 border-t-brand-600"
          aria-hidden="true"
        />

        <p role="status" className="mt-4 font-medium">
          Checking your session...
        </p>

      </Card>
    );
  }

  if (isAuthenticated) {
    return <Navigate to={nextPath} replace />;
  }

  return (
    <section className="flex min-h-[60vh] items-center justify-center">

      <Card className="w-full max-w-lg text-center">

        <div className="mx-auto flex size-14 items-center justify-center rounded-2xl bg-brand-50 text-brand-700">
          <span className="text-2xl font-bold" aria-hidden="true">
            U
          </span>
        </div>

        <p className="mt-6 text-sm font-semibold uppercase tracking-widest text-brand-600">
          UNIPU Data
        </p>

        <h1 className="mt-2 text-2xl font-bold tracking-tight">
          Sign in to your account
        </h1>

        <p className="mt-3 text-sm leading-6 text-muted">
          Access the university research data repository using your
          institutional Google account.
        </p>

        {errorMessage && (
          <p
            role="alert"
            className="mt-6 rounded-lg bg-red-50 px-4 py-3 text-sm text-red-700"
          >
            {errorMessage}
          </p>
        )}

        {error && (
          <p
            role="alert"
            className="mt-4 rounded-lg bg-red-50 px-4 py-3 text-sm text-red-700"
          >
            Unable to verify your current session: {error}
          </p>
        )}

        <button
          type="button"
          onClick={() => signIn(nextPath)}
          className="mt-8 w-full rounded-lg bg-brand-600 px-5 py-3 font-semibold text-white transition-colors hover:bg-brand-700"
        >
          Sign in with Google
        </button>

        <p className="mt-5 text-xs leading-5 text-muted">
          Only authorized university accounts can access the platform.
        </p>

      </Card>

    </section>
  );
}

export default LoginPage;