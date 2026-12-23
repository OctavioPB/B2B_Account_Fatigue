"use client";

import { useQuery } from "@tanstack/react-query";
import { useAuthStore } from "@/lib/store/auth";

export interface Loaded<T> {
  data: T | undefined;
  isLoading: boolean;
  error: unknown;
  refetch: () => void;
}

/** Reads from the API, or returns the sample when the user is in the demo. */
export function useLive<T>(
  key: readonly unknown[],
  load: (token: string) => Promise<T>,
  sample: () => T,
  refetchInterval?: number,
): Loaded<T> {
  const token = useAuthStore((s) => s.token) ?? "";
  const isDemo = useAuthStore((s) => s.isDemo);
  const query = useQuery({
    // The token is part of the key, so another workspace never sees cached data
    queryKey: [...key, token],
    queryFn: () => load(token),
    enabled: Boolean(token) && !isDemo,
    refetchInterval,
  });
  if (isDemo) return { data: sample(), isLoading: false, error: null, refetch: () => undefined };
  return {
    data: query.data,
    isLoading: query.isLoading,
    error: query.error,
    refetch: () => void query.refetch(),
  };
}

export function useSession() {
  const token = useAuthStore((s) => s.token) ?? "";
  const isDemo = useAuthStore((s) => s.isDemo);
  const role = useAuthStore((s) => s.role);
  return { token, isDemo, role };
}
