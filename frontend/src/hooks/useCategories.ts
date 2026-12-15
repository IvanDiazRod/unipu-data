
import { useQuery } from "@tanstack/react-query";

import { getCategories } from "../services/api";

export function useCategories() {
  return useQuery({
    queryKey: ["datasets", "categories"],
    queryFn: getCategories,
    staleTime: 5 * 60 * 1000,
  });
}