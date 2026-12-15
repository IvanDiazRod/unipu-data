import { useQuery } from "@tanstack/react-query";

import { getApiMeta } from "../services/api";

export function useApiMeta() {
  return useQuery({
    queryKey: ["api-meta"],
    queryFn: getApiMeta,
    staleTime: 5 * 60 * 1000,
  });
}