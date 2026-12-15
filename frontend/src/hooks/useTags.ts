
import { useQuery } from "@tanstack/react-query";

import { getTags } from "../services/api";

export function useTags(prefix: string, limit = 10) {
  const normalizedPrefix = prefix.trim().toLowerCase();

  return useQuery({
    queryKey: ["datasets", "tags", normalizedPrefix, limit],
    queryFn: () =>
      getTags({
        prefix: normalizedPrefix,
        limit,
      }),
    enabled: normalizedPrefix.length > 0,
    staleTime: 30 * 1000,
  });
}