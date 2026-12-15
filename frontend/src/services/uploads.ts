
import {
  ApiError,
  apiRequest,
} from "./api";

import type {
  DatasetVersion,
  UploadChunkResponse,
  UploadSession,
} from "../types/api";

/**
 * Progress information for one chunk upload.
 */
export interface UploadProgress {
  loaded: number;
  total: number;
  percentage: number;
}

export type UploadProgressCallback = (
  progress: UploadProgress,
) => void;

/**
 * Calculate the SHA-256 hash of a file chunk.
 *
 * The backend verifies this hash before storing the chunk.
 */
export async function calculateChunkSha256(
  chunk: Blob,
): Promise<string> {
  const digest = await globalThis.crypto.subtle.digest(
    "SHA-256",
    await chunk.arrayBuffer(),
  );

  return Array.from(new Uint8Array(digest))
    .map((byte) => byte.toString(16).padStart(2, "0"))
    .join("");
}

/**
 * Start a new upload session.
 *
 * The backend reserves the file size from the user's quota
 * before receiving any file bytes.
 */
export function startUpload(
  datasetId: string,
  file: Pick<File, "name" | "size">,
): Promise<UploadSession> {
  return apiRequest<UploadSession>(
    `/api/v1/datasets/${encodeURIComponent(datasetId)}/uploads`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        filename: file.name,
        size: file.size,
      }),
    },
  );
}

/**
 * Retrieve the current state of an upload.
 *
 * The received array contains the indexes of chunks
 * already stored by the backend.
 */
export function getUploadStatus(
  uploadId: string,
): Promise<UploadSession> {
  return apiRequest<UploadSession>(
    `/api/v1/uploads/${encodeURIComponent(uploadId)}`,
  );
}

/**
 * Convert an XMLHttpRequest error response into ApiError.
 */
function createUploadError(xhr: XMLHttpRequest): ApiError {
  let message = `Upload failed: ${xhr.status} ${xhr.statusText}`;
  let code: string | undefined;

  if (xhr.responseText) {
    try {
      const payload = JSON.parse(xhr.responseText) as {
        error?: {
          message?: unknown;
          code?: unknown;
        };
      };

      if (typeof payload.error?.message === "string") {
        message = payload.error.message;
      }

      if (typeof payload.error?.code === "string") {
        code = payload.error.code;
      }
    } catch {
      // Keep the default HTTP error message.
    }
  }

  return new ApiError(message, xhr.status, code);
}

/**
 * Upload one raw binary chunk.
 *
 * XMLHttpRequest is used instead of fetch because it provides
 * upload progress events.
 *
 * The SHA-256 hash is calculated automatically.
 */

export async function uploadChunk(
  uploadId: string,
  chunkNumber: number,
  chunk: Blob,
  onProgress?: UploadProgressCallback,
  signal?: AbortSignal,
): Promise<UploadChunkResponse> {
  const sha256 = await calculateChunkSha256(chunk);

  if (signal?.aborted) {
    throw new DOMException("Upload cancelled.", "AbortError");
  }

  return new Promise<UploadChunkResponse>((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    let settled = false;

    const cleanup = () => {
      signal?.removeEventListener("abort", abortRequest);
    };

    const succeed = (response: UploadChunkResponse) => {
      if (settled) return;

      settled = true;
      cleanup();
      resolve(response);
    };

    const fail = (error: Error) => {
      if (settled) return;

      settled = true;
      cleanup();
      reject(error);
    };

    const abortRequest = () => xhr.abort();

    xhr.open(
      "PUT",
      `/api/v1/uploads/${encodeURIComponent(uploadId)}/chunks/${chunkNumber}`,
    );

    xhr.withCredentials = true;

    xhr.setRequestHeader("Accept", "application/json");
    xhr.setRequestHeader(
      "Content-Type",
      "application/octet-stream",
    );
    xhr.setRequestHeader("X-Chunk-SHA256", sha256);

    xhr.upload.addEventListener("progress", (event) => {
      if (!onProgress) return;

      const total = event.lengthComputable
        ? event.total
        : chunk.size;

      const loaded = event.loaded;

      onProgress({
        loaded,
        total,
        percentage:
          total > 0
            ? Math.min(100, (loaded / total) * 100)
            : 0,
      });
    });

    xhr.addEventListener("load", () => {
      if (xhr.status < 200 || xhr.status >= 300) {
        fail(createUploadError(xhr));
        return;
      }

      try {
        const response = JSON.parse(
          xhr.responseText,
        ) as UploadChunkResponse;

        succeed(response);
      } catch {
        fail(
          new ApiError(
            "The server returned an invalid upload response.",
            xhr.status,
            "invalid_response",
          ),
        );
      }
    });

    xhr.addEventListener("error", () => {
      fail(
        new ApiError(
          "A network error occurred while uploading the chunk.",
          0,
          "network_error",
        ),
      );
    });

    xhr.addEventListener("abort", () => {
      fail(
        new DOMException(
          "Upload cancelled.",
          "AbortError",
        ),
      );
    });

    signal?.addEventListener(
      "abort",
      abortRequest,
      { once: true },
    );

    if (signal?.aborted) {
      xhr.abort();
      return;
    }

    xhr.send(chunk);
  });
}

/**
 * Cancel an upload session.
 *
 * The backend removes stored chunks and releases the
 * quota reserved for the upload.
 */
export function abortUpload(
  uploadId: string,
): Promise<void> {
  return apiRequest<void>(
    `/api/v1/uploads/${encodeURIComponent(uploadId)}`,
    {
      method: "DELETE",
    },
  );
}

/**
 * Finalize all completed upload sessions into a new dataset version.
 */
export function finalizeVersion(
  datasetId: string,
  uploadIds: string[],
  note = "",
): Promise<DatasetVersion> {
  return apiRequest<DatasetVersion>(
    `/api/v1/datasets/${encodeURIComponent(datasetId)}/versions`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        uploads: uploadIds,
        note,
      }),
    },
  );
}