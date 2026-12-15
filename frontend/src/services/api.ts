
import type {
  ApiMeta,
  AuthUser,
  DatasetCreateRequest,
  DatasetCreatedResponse,
  DatasetListResponse,
  DatasetCategoryListResponse,
  DatasetTagListResponse,
  GetDatasetsParams,
  Dataset,
  DatasetVisibility,
} from "../types/api";

/**
 * Standard API error with HTTP status and backend error code.
 */
export class ApiError extends Error {
  readonly status: number;
  readonly code?: string;

  constructor(message: string, status: number, code?: string) {
    super(message);

    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

/**
 * Generic request to the UNIPU Data API.
 */
export async function apiRequest<T>(
  url: string,
  options: RequestInit = {},
): Promise<T> {
  const headers = new Headers(options.headers);

  headers.set("Accept", "application/json");

  const response = await fetch(url, {
    ...options,
    headers,
    credentials: "include",
  });

  if (!response.ok) {
    let message = `API request failed: ${response.status} ${response.statusText}`;
    let code: string | undefined;

    try {
      const payload = await response.json();

      if (payload.error?.message) {
        message = payload.error.message;
      }

      if (payload.error?.code) {
        code = payload.error.code;
      }
    } catch {
      // Keep the default HTTP error message.
    }

    throw new ApiError(message, response.status, code);
  }

  if (response.status === 204) {
    return undefined as T;
  }

  return (await response.json()) as T;
}

/**
 * Retrieve API information.
 */
export function getApiMeta(): Promise<ApiMeta> {
  return apiRequest<ApiMeta>("/api/v1/meta");
}

/**
 * Retrieve visible datasets with pagination.
 */
export function getDatasets({
  page,
  perPage,
}: GetDatasetsParams): Promise<DatasetListResponse> {
  const params = new URLSearchParams({
    page: String(page),
    per_page: String(perPage),
  });

  return apiRequest<DatasetListResponse>(
    `/api/v1/datasets?${params.toString()}`,
  );
}

/**
 * Retrieve the currently authenticated user.
 * A 401 means that there is no active session.
 */
export async function getCurrentUser(): Promise<AuthUser | null> {
  try {
    return await apiRequest<AuthUser>("/api/v1/auth/me");
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      return null;
    }

    throw error;
  }
}

/**
 * Build the Google sign-in URL.
 *
 * The browser must navigate to this URL so it can follow
 * the redirects between our backend and Google.
 */
export function getGoogleLoginUrl(nextPath?: string): string {
  const params = new URLSearchParams();

  if (nextPath) {
    params.set("next", nextPath);
  }

  const query = params.toString();

  return query
    ? `/api/v1/auth/google/login?${query}`
    : "/api/v1/auth/google/login";
}

/**
 * Sign out the current user.
 */
export function logout(): Promise<void> {
  return apiRequest<void>("/api/v1/auth/logout", {
    method: "POST",
  });
}

/**
 * Create a dataset with its metadata.
 */
export function createDataset(
  payload: DatasetCreateRequest,
): Promise<DatasetCreatedResponse> {
  return apiRequest<DatasetCreatedResponse>("/api/v1/datasets", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify(payload),
  });
}

/**
 * Retrieve the available dataset categories.
 */
export function getCategories(): Promise<DatasetCategoryListResponse> {
  return apiRequest<DatasetCategoryListResponse>(
    "/api/v1/categories",
  );
}

/**
 * Parameters for retrieving tag suggestions.
 */
interface GetTagsParams {
  prefix: string;
  limit?: number;
}

/**
 * Retrieve tag suggestions matching a prefix.
 */
export function getTags({
  prefix,
  limit = 10,
}: GetTagsParams): Promise<DatasetTagListResponse> {
  const params = new URLSearchParams({
    prefix,
    limit: String(limit),
  });

  return apiRequest<DatasetTagListResponse>(
    `/api/v1/tags?${params.toString()}`,
  );
}


/**
 * Change the visibility of a dataset.
 *
 * The backend only allows public or domain visibility
 * after the first completed version exists.
 */
export function changeDatasetVisibility(
  datasetId: string,
  visibility: DatasetVisibility,
): Promise<Dataset> {
  return apiRequest<Dataset>(
    `/api/v1/datasets/${encodeURIComponent(datasetId)}/visibility`,
    {
      method: "PATCH",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ visibility }),
    },
  );
}