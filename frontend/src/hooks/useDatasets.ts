import {
  keepPreviousData,
  useQuery,
} from "@tanstack/react-query";

import { getDatasets } from "../services/api";

export function useDatasets(page: number, perPage: number) {
  return useQuery({
    queryKey: ["datasets", { page, perPage }],
    queryFn: () => getDatasets({ page, perPage }),
    staleTime: 30 * 1000,
    placeholderData: keepPreviousData,
  });
}