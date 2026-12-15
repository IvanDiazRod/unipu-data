
import { useState } from "react";
import { Link, NavLink } from "react-router";

import { useAuth } from "../../hooks/useAuth";

function Header() {
  const [isMenuOpen, setIsMenuOpen] = useState(false);
  const [signOutError, setSignOutError] = useState<string | null>(null);

  const {
    user,
    isAuthenticated,
    isLoading,
    isSigningOut,
    signIn,
    signOut,
  } = useAuth();

  const desktopLinkClass = ({ isActive }: { isActive: boolean }) =>
    `rounded-lg px-4 py-2 text-sm font-medium transition-colors ${
      isActive
        ? "bg-brand-50 text-brand-700"
        : "text-muted hover:bg-canvas hover:text-ink"
    }`;

  const mobileLinkClass = ({ isActive }: { isActive: boolean }) =>
    `block rounded-lg px-4 py-3 text-sm font-medium transition-colors ${
      isActive
        ? "bg-brand-50 text-brand-700"
        : "text-muted hover:bg-canvas hover:text-ink"
    }`;

  const closeMenu = () => setIsMenuOpen(false);

  const handleSignOut = async () => {
    setSignOutError(null);

    try {
      await signOut();
      closeMenu();
    } catch (error) {
      setSignOutError(
        error instanceof Error
          ? error.message
          : "Unable to sign out. Please try again.",
      );
    }
  };

  const accountName =
    user?.display_name || user?.handle || user?.email;

  return (
    <header className="sticky top-0 z-50 border-b border-border bg-surface/95 backdrop-blur">

      <div className="mx-auto flex h-18 max-w-7xl items-center justify-between gap-4 px-4 sm:px-6 lg:px-8">

        {/* Brand */}
        <Link
          to="/"
          onClick={closeMenu}
          className="flex shrink-0 items-center gap-3"
          aria-label="UNIPU Data home"
        >
          <span className="flex size-10 items-center justify-center rounded-xl bg-ink text-lg font-bold text-white">
            U
          </span>

          <span>
            <span className="block text-base font-bold tracking-tight text-ink">
              UNIPU Data
            </span>

            <span className="block text-xs text-muted">
              Research data repository
            </span>
          </span>
        </Link>

        {/* Desktop navigation */}
        <nav
          aria-label="Main navigation"
          className="hidden items-center gap-1 md:flex"
        >
          <NavLink
            to="/"
            end
            className={desktopLinkClass}
          >
            Home
          </NavLink>

          <NavLink
            to="/datasets"
            className={desktopLinkClass}
          >
            Explore datasets
          </NavLink>
        </nav>

        {/* Desktop authentication */}
        <div className="hidden items-center gap-3 md:flex">

          {isLoading ? (
            <span
              role="status"
              className="text-sm text-muted"
            >
              Checking session...
            </span>
          ) : isAuthenticated && user ? (
            <>
              <div className="max-w-40 text-right">
                <p className="truncate text-sm font-semibold text-ink">
                  {accountName}
                </p>

                <p className="truncate text-xs text-muted">
                  {user.email}
                </p>
              </div>

              <button
                type="button"
                onClick={() => void handleSignOut()}
                disabled={isSigningOut}
                className="rounded-lg border border-border px-4 py-2 text-sm font-medium transition-colors hover:bg-canvas disabled:cursor-not-allowed disabled:opacity-50"
              >
                {isSigningOut ? "Signing out..." : "Sign out"}
              </button>
            </>
          ) : (
            <button
              type="button"
              onClick={() => signIn()}
              className="rounded-lg bg-brand-600 px-4 py-2 text-sm font-semibold text-white transition-colors hover:bg-brand-700"
            >
              Sign in with Google
            </button>
          )}

        </div>

        {/* Mobile menu button */}
        <button
          type="button"
          className="flex size-10 shrink-0 items-center justify-center rounded-lg text-ink transition-colors hover:bg-canvas md:hidden"
          aria-label={isMenuOpen ? "Close navigation menu" : "Open navigation menu"}
          aria-expanded={isMenuOpen}
          aria-controls="mobile-navigation"
          onClick={() => setIsMenuOpen((previous) => !previous)}
        >
          {isMenuOpen ? (
            /* Close icon */
            <svg
              xmlns="http://www.w3.org/2000/svg"
              width="24"
              height="24"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
              aria-hidden="true"
            >
              <path d="M18 6 6 18" />
              <path d="m6 6 12 12" />
            </svg>
          ) : (
            /* Menu icon */
            <svg
              xmlns="http://www.w3.org/2000/svg"
              width="24"
              height="24"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
              aria-hidden="true"
            >
              <path d="M4 6h16" />
              <path d="M4 12h16" />
              <path d="M4 18h16" />
            </svg>
          )}
        </button>

      </div>

      {/* Mobile navigation */}
      {isMenuOpen && (
        <nav
          id="mobile-navigation"
          aria-label="Mobile navigation"
          className="border-t border-border bg-surface px-4 py-3 md:hidden"
        >
          <div className="mx-auto flex max-w-7xl flex-col gap-1">

            <NavLink
              to="/"
              end
              className={mobileLinkClass}
              onClick={closeMenu}
            >
              Home
            </NavLink>

            <NavLink
              to="/datasets"
              className={mobileLinkClass}
              onClick={closeMenu}
            >
              Explore datasets
            </NavLink>

            <div className="mt-3 border-t border-border pt-3">

              {isLoading ? (
                <p className="px-3 py-2 text-sm text-muted" role="status">
                  Checking session...
                </p>
              ) : isAuthenticated && user ? (
                <div className="space-y-3 px-3">

                  <div>
                    <p className="text-sm font-semibold text-ink">
                      {accountName}
                    </p>

                    <p className="text-xs text-muted">
                      {user.email}
                    </p>
                  </div>

                  <button
                    type="button"
                    onClick={() => void handleSignOut()}
                    disabled={isSigningOut}
                    className="w-full rounded-lg border border-border px-4 py-3 text-left text-sm font-medium hover:bg-canvas disabled:opacity-50"
                  >
                    {isSigningOut ? "Signing out..." : "Sign out"}
                  </button>

                </div>
              ) : (
                <button
                  type="button"
                  onClick={() => signIn()}
                  className="w-full rounded-lg bg-brand-600 px-4 py-3 text-left text-sm font-semibold text-white hover:bg-brand-700"
                >
                  Sign in with Google
                </button>
              )}

              {signOutError && (
                <p
                  role="alert"
                  className="mt-3 px-3 text-sm text-red-600"
                >
                  {signOutError}
                </p>
              )}

            </div>

          </div>
        </nav>
      )}

      {signOutError && !isMenuOpen && (
        <p
          role="alert"
          className="border-t border-border px-4 py-2 text-center text-sm text-red-600"
        >
          {signOutError}
        </p>
      )}

    </header>
  );
}

export default Header;