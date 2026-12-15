
import {
  createContext,
  useCallback,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import {
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";

import {
  getCurrentUser,
  getGoogleLoginUrl,
  logout,
} from "../services/api";

import type { AuthUser } from "../types/api";

const AUTH_QUERY_KEY = ["auth", "me"] as const;

interface AuthContextValue {
  user: AuthUser | null;
  isAuthenticated: boolean;
  isLoading: boolean;
  isSigningOut: boolean;
  error: string | null;
  signIn: (nextPath?: string) => void;
  signOut: () => Promise<void>;
  refreshUser: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | undefined>(undefined);

interface AuthProviderProps {
  children: ReactNode;
}

export function AuthProvider({ children }: AuthProviderProps) {
  const queryClient = useQueryClient();
  const [isSigningOut, setIsSigningOut] = useState(false);

  const {
    data,
    isPending,
    error,
    refetch,
  } = useQuery<AuthUser | null>({
    queryKey: AUTH_QUERY_KEY,
    queryFn: getCurrentUser,
    retry: false,
    staleTime: 5 * 60 * 1000,
  });

  const user = data ?? null;

  /**
   * Navigate to the backend Google login endpoint.
   * The backend handles the OAuth redirects and session cookie.
   */
  const signIn = useCallback((nextPath?: string) => {
    const currentPath = [
      window.location.pathname,
      window.location.search,
      window.location.hash,
    ].join("");

    window.location.assign(
      getGoogleLoginUrl(nextPath ?? currentPath),
    );
  }, []);

  /**
   * Sign out and clear the cached authenticated user.
   */
  const signOut = useCallback(async () => {
    setIsSigningOut(true);

    try {
      await logout();

      queryClient.setQueryData<AuthUser | null>(
        AUTH_QUERY_KEY,
        null,
      );
    } finally {
      setIsSigningOut(false);
    }
  }, [queryClient]);

  /**
   * Explicitly refresh the current session.
   */
  const refreshUser = useCallback(async () => {
    await refetch();
  }, [refetch]);

  const contextValue = useMemo<AuthContextValue>(
    () => ({
      user,
      isAuthenticated: user !== null,
      isLoading: isPending,
      isSigningOut,
      error: error instanceof Error ? error.message : null,
      signIn,
      signOut,
      refreshUser,
    }),
    [
      user,
      isPending,
      isSigningOut,
      error,
      signIn,
      signOut,
      refreshUser,
    ],
  );

  return (
    <AuthContext.Provider value={contextValue}>
      {children}
    </AuthContext.Provider>
  );
}

export default AuthContext;