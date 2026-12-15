
import { useCallback, useRef, useState } from "react";

import {
  abortUpload,
  finalizeVersion,
  getUploadStatus,
  startUpload,
  uploadChunk,
} from "../services/uploads";

import type {
  DatasetVersion,
  UploadSession,
} from "../types/api";

const MAX_FILES_PER_VERSION = 20;

export type FileUploadStatus =
  | "pending"
  | "starting"
  | "uploading"
  | "uploaded"
  | "finalizing"
  | "completed"
  | "failed"
  | "cancelling"
  | "cancelled";

export interface UploadFileItem {
  id: string;
  file: File;
  status: FileUploadStatus;
  progress: number;
  uploadedBytes: number;
  session: UploadSession | null;
  error: string | null;
}

function errorMessage(error: unknown): string {
  if (error instanceof Error) {
    return error.message;
  }

  return "An unexpected upload error occurred.";
}

function createAbortError(): DOMException {
  return new DOMException(
    "Upload cancelled.",
    "AbortError",
  );
}

function receivedBytes(
  session: UploadSession,
  chunks: Set<number>,
): number {
  let total = 0;

  for (const chunkNumber of chunks) {
    const offset = chunkNumber * session.chunk_size;

    const length = Math.max(
      0,
      Math.min(
        session.chunk_size,
        session.size - offset,
      ),
    );

    total += length;
  }

  return total;
}

export function useUpload() {
  const [uploads, setUploads] = useState<UploadFileItem[]>([]);
  const [isProcessing, setIsProcessing] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Keep the latest state available to asynchronous operations.
  const uploadsRef = useRef<UploadFileItem[]>([]);

  const processingRef = useRef(false);

  const controllersRef = useRef(
    new Map<string, AbortController>(),
  );

  const cancelledIdsRef = useRef(new Set<string>());

  const runCancelledRef = useRef(false);

  function commitUploads(next: UploadFileItem[]) {
    uploadsRef.current = next;
    setUploads(next);
  }

  const updateUpload = useCallback(
    (id: string, changes: Partial<UploadFileItem>) => {
      const next = uploadsRef.current.map((item) =>
        item.id === id
          ? { ...item, ...changes }
          : item,
      );

      uploadsRef.current = next;
      setUploads(next);
    },
    [],
  );

  // ---------------------------------------------------------------------------
  // Add files
  // ---------------------------------------------------------------------------

  const addFiles = useCallback(
    (selectedFiles: FileList | File[]) => {
      const incoming = Array.from(selectedFiles);

      const existing = uploadsRef.current.filter(
        (item) =>
          item.status !== "cancelled" &&
          item.status !== "completed",
      );

      const availableSlots = Math.max(
        0,
        MAX_FILES_PER_VERSION - existing.length,
      );

      const knownFiles = new Set(
        existing.map(
          (item) =>
            `${item.file.name}|${item.file.size}|${item.file.lastModified}`,
        ),
      );

      const additions: UploadFileItem[] = [];

      for (const file of incoming) {
        const key = `${file.name}|${file.size}|${file.lastModified}`;

        if (knownFiles.has(key)) {
          continue;
        }

        if (additions.length >= availableSlots) {
          break;
        }

        knownFiles.add(key);

        additions.push({
          id: globalThis.crypto.randomUUID(),
          file,
          status: file.size === 0 ? "failed" : "pending",
          progress: 0,
          uploadedBytes: 0,
          session: null,
          error:
            file.size === 0
              ? "Empty files cannot be uploaded."
              : null,
        });
      }

      commitUploads([
        ...uploadsRef.current,
        ...additions,
      ]);

      if (additions.length < incoming.length) {
        setError(
          `Some files were not added. A version supports a maximum of ${MAX_FILES_PER_VERSION} files, and duplicate selections are ignored.`,
        );
      } else {
        setError(null);
      }
    },
    [],
  );

  // ---------------------------------------------------------------------------
  // Cancel an upload
  // ---------------------------------------------------------------------------

  const cancelFile = useCallback(
    async (fileId: string): Promise<void> => {
      const item = uploadsRef.current.find(
        (upload) => upload.id === fileId,
      );

      if (!item || item.status === "completed") {
        return;
      }

      if (item.status === "finalizing") {
        throw new Error(
          "The version is already being finalized.",
        );
      }

      cancelledIdsRef.current.add(fileId);

      if (processingRef.current) {
        runCancelledRef.current = true;
      }

      updateUpload(fileId, {
        status: "cancelling",
        error: null,
      });

      // Abort the current binary transfer, if any.
      controllersRef.current.get(fileId)?.abort();

      try {
        if (item.session?.status === "open") {
          try {
            await abortUpload(item.session.upload_id);
          } catch (abortError) {
            // A cancellation can race with the server.
            // Check the actual session state before deciding.
            const latest = await getUploadStatus(
              item.session.upload_id,
            );

            if (latest.status === "open") {
              throw abortError;
            }

            if (
              latest.status !== "aborted" &&
              latest.status !== "expired"
            ) {
              throw abortError;
            }
          }
        }

        updateUpload(fileId, {
          status: "cancelled",
          progress: 0,
          uploadedBytes: 0,
          session: item.session
            ? { ...item.session, status: "aborted" }
            : null,
        });
      } catch (cancelError) {
        cancelledIdsRef.current.delete(fileId);

        updateUpload(fileId, {
          status: "failed",
          error: errorMessage(cancelError),
        });

        throw cancelError;
      } finally {
        controllersRef.current.delete(fileId);
      }
    },
    [updateUpload],
  );

  // ---------------------------------------------------------------------------
  // Remove a file from the list
  // ---------------------------------------------------------------------------

  const removeFile = useCallback(
    async (fileId: string): Promise<void> => {
      const item = uploadsRef.current.find(
        (upload) => upload.id === fileId,
      );

      if (!item) return;

      if (
        item.status !== "completed" &&
        item.status !== "cancelled"
      ) {
        await cancelFile(fileId);
      }

      const next = uploadsRef.current.filter(
        (upload) => upload.id !== fileId,
      );

      commitUploads(next);
      cancelledIdsRef.current.delete(fileId);
    },
    [cancelFile],
  );

  // ---------------------------------------------------------------------------
  // Upload and resume
  // ---------------------------------------------------------------------------

  const uploadAll = useCallback(
    async (
      datasetId: string,
      note = "",
    ): Promise<DatasetVersion> => {
      if (processingRef.current) {
        throw new Error(
          "An upload operation is already running.",
        );
      }

      const candidates = uploadsRef.current.filter(
        (item) =>
          item.status !== "cancelled" &&
          item.status !== "completed",
      );

      if (candidates.length === 0) {
        throw new Error("There are no files to upload.");
      }

      if (candidates.length > MAX_FILES_PER_VERSION) {
        throw new Error(
          `A version can contain at most ${MAX_FILES_PER_VERSION} files.`,
        );
      }

      processingRef.current = true;
      runCancelledRef.current = false;

      cancelledIdsRef.current.clear();

      setIsProcessing(true);
      setError(null);

      let activeFileId: string | null = null;

      try {
        // Process files sequentially to avoid overwhelming the API.
        for (const candidate of candidates) {
          activeFileId = candidate.id;

          if (runCancelledRef.current) {
            throw createAbortError();
          }

          const current = uploadsRef.current.find(
            (item) => item.id === candidate.id,
          );

          if (!current) continue;

          if (current.status === "cancelled") {
            continue;
          }

          const controller = new AbortController();

          controllersRef.current.set(
            current.id,
            controller,
          );

          updateUpload(current.id, {
            status: "starting",
            error: null,
          });

          // Reuse an existing session when resuming.
          let session: UploadSession;

          if (current.session) {
            session = await getUploadStatus(
              current.session.upload_id,
            );
          } else {
            session = await startUpload(
              datasetId,
              current.file,
            );
          }

          // Cancellation may happen while a new session is being created.
          if (
            cancelledIdsRef.current.has(current.id) ||
            controller.signal.aborted
          ) {
            if (session.status === "open") {
              await abortUpload(session.upload_id);
            }

            updateUpload(current.id, {
              status: "cancelled",
              session: {
                ...session,
                status: "aborted",
              },
            });

            throw createAbortError();
          }

          if (session.status !== "open") {
            throw new Error(
              `Upload ${session.filename} is ${session.status} and cannot be resumed.`,
            );
          }

          if (session.size !== current.file.size) {
            throw new Error(
              `The selected file ${current.file.name} does not match the existing upload session.`,
            );
          }

          updateUpload(current.id, {
            session,
            progress: 0,
            uploadedBytes: 0,
            status: "uploading",
          });

          const received = new Set(session.received);

          let completedBytes = receivedBytes(
            session,
            received,
          );

          updateUpload(current.id, {
            uploadedBytes: completedBytes,
            progress:
              (completedBytes / session.size) * 100,
          });

          // Send only chunks that have not arrived yet.
          for (
            let chunkNumber = 0;
            chunkNumber < session.total_chunks;
            chunkNumber += 1
          ) {
            if (
              controller.signal.aborted ||
              runCancelledRef.current
            ) {
              throw createAbortError();
            }

            if (received.has(chunkNumber)) {
              continue;
            }

            const start = chunkNumber * session.chunk_size;

            const end = Math.min(
              start + session.chunk_size,
              session.size,
            );

            const chunk = current.file.slice(start, end);

            const result = await uploadChunk(
              session.upload_id,
              chunkNumber,
              chunk,
              (progress) => {
                const currentBytes = Math.min(
                  session.size,
                  completedBytes + progress.loaded,
                );

                updateUpload(current.id, {
                  uploadedBytes: currentBytes,
                  progress:
                    (currentBytes / session.size) * 100,
                });
              },
              controller.signal,
            );

            received.add(chunkNumber);

            completedBytes = receivedBytes(
              session,
              received,
            );

            session = {
              ...session,
              received: [...received].sort(
                (a, b) => a - b,
              ),
            };

            updateUpload(current.id, {
              session,
              uploadedBytes: completedBytes,
              progress:
                (completedBytes / session.size) * 100,
            });

            if (
              result.received !== received.size ||
              result.total !== session.total_chunks
            ) {
              throw new Error(
                "The server returned an unexpected chunk status.",
              );
            }
          }

          controllersRef.current.delete(current.id);

          updateUpload(current.id, {
            status: "uploaded",
            progress: 100,
            uploadedBytes: session.size,
            session,
          });
        }

        if (runCancelledRef.current) {
          throw createAbortError();
        }

        // Every selected file must be uploaded before finalization.
        const candidateIds = new Set(
          candidates.map((item) => item.id),
        );

        const ready = uploadsRef.current.filter(
          (item) =>
            candidateIds.has(item.id) &&
            item.status === "uploaded" &&
            item.session !== null,
        );

        if (ready.length !== candidates.length) {
          throw new Error(
            "Not all files are ready to be finalized.",
          );
        }

        for (const item of ready) {
          updateUpload(item.id, {
            status: "finalizing",
          });
        }

        // All completed sessions become one immutable version.
        const version = await finalizeVersion(
          datasetId,
          ready.map((item) => item.session!.upload_id),
          note,
        );

        for (const item of ready) {
          updateUpload(item.id, {
            status: "completed",
            progress: 100,
            uploadedBytes: item.file.size,
            session: item.session
              ? { ...item.session, status: "completed" }
              : null,
            error: null,
          });
        }

        return version;
      } catch (uploadError) {
        const message = errorMessage(uploadError);

        if (activeFileId) {
          if (
            !cancelledIdsRef.current.has(activeFileId)
          ) {
            updateUpload(activeFileId, {
              status: "failed",
              error: message,
            });
          }
        }

        // Finalization can fail after several files are ready.
        // Leave them available for a later retry.
        for (const item of uploadsRef.current) {
          if (item.status === "finalizing") {
            updateUpload(item.id, {
              status: "failed",
              error: message,
            });
          }
        }

        setError(message);

        throw uploadError;
      } finally {
        controllersRef.current.clear();

        processingRef.current = false;
        runCancelledRef.current = false;

        setIsProcessing(false);
      }
    },
    [updateUpload],
  );

  return {
    uploads,
    isProcessing,
    error,
    addFiles,
    removeFile,
    cancelFile,
    uploadAll,
  };
}