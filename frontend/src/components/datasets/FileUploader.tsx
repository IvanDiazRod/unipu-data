import { useRef, useState } from "react";
import type { ChangeEvent, DragEvent, KeyboardEvent } from "react";

import type { UploadFileItem } from "../../hooks/useUpload";

interface FileUploaderProps {
  uploads: UploadFileItem[];
  onFilesSelected: (files: FileList | File[]) => void;
  onRemove: (id: string) => Promise<void>;
  disabled?: boolean;
  selectionDisabled?: boolean;
  error?: string | null;
}

const ACCEPTED_FORMATS = ".csv,.tsv,.xls,.xlsx,.json,.jsonl";
const MAX_FILES = 20;

function formatFileSize(bytes: number): string {
  if (bytes < 1024) {
    return `${bytes} B`;
  }

  if (bytes < 1024 * 1024) {
    return `${(bytes / 1024).toFixed(1)} KB`;
  }

  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function statusLabel(status: UploadFileItem["status"]): string {
  const labels: Record<UploadFileItem["status"], string> = {
    pending: "Ready",
    starting: "Preparing upload...",
    uploading: "Uploading...",
    uploaded: "Ready to finalize",
    finalizing: "Creating version...",
    completed: "Completed",
    failed: "Upload failed",
    cancelling: "Cancelling...",
    cancelled: "Cancelled",
  };

  return labels[status];
}

function statusColor(status: UploadFileItem["status"]): string {
  switch (status) {
    case "completed":
    case "uploaded":
      return "text-green-600";

    case "failed":
      return "text-red-600";

    case "starting":
    case "uploading":
    case "finalizing":
      return "text-brand-600";

    case "cancelled":
    case "cancelling":
    default:
      return "text-muted";
  }
}

function fileIcon(filename: string): string {
  const extension = filename.split(".").pop()?.toLowerCase();

  if (extension === "xls" || extension === "xlsx") {
    return "XLS";
  }

  if (extension === "json" || extension === "jsonl") {
    return "JSON";
  }

  if (extension === "csv" || extension === "tsv") {
    return "CSV";
  }

  return "FILE";
}

function FileUploader({
  uploads,
  onFilesSelected,
  onRemove,
  disabled = false,
  selectionDisabled = false,
  error,
}: FileUploaderProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [isDragging, setIsDragging] = useState(false);

  // Cancelled files no longer occupy a slot.
  const selectedFiles = uploads.filter(
    (item) => item.status !== "cancelled",
  );

  const remainingSlots = Math.max(
    0,
    MAX_FILES - selectedFiles.length,
  );

  // Selection can be blocked independently of file removal.
  const selectionBlocked =
    disabled || selectionDisabled || remainingSlots === 0;

  function openFilePicker() {
    if (selectionBlocked) {
      return;
    }

    inputRef.current?.click();
  }

  function handleFileSelection(event: ChangeEvent<HTMLInputElement>) {
    const files = event.currentTarget.files;

    if (!selectionBlocked && files && files.length > 0) {
      onFilesSelected(files);
    }

    // Allows selecting the same file again later.
    event.currentTarget.value = "";
  }

  function handleDropZoneKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (
      event.key === "Enter" ||
      event.key === " "
    ) {
      event.preventDefault();
      openFilePicker();
    }
  }

  function handleDragEnter(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();

    if (selectionBlocked) {
      setIsDragging(false);
      return;
    }

    setIsDragging(true);
  }

  function handleDragOver(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();

    if (!selectionBlocked) {
      setIsDragging(true);
    }
  }

  function handleDragLeave(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();

    const nextTarget = event.relatedTarget;

    if (
      nextTarget instanceof Node &&
      event.currentTarget.contains(nextTarget)
    ) {
      return;
    }

    setIsDragging(false);
  }

  function handleDrop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setIsDragging(false);

    if (selectionBlocked) {
      return;
    }

    const files = event.dataTransfer.files;

    if (files.length > 0) {
      onFilesSelected(files);
    }
  }

  async function handleRemove(id: string) {
    try {
      await onRemove(id);
    } catch {
      // The upload hook exposes the corresponding error.
    }
  }

  function getRemoveButtonLabel(status: UploadFileItem["status"]): string {
    if (status === "starting" || status === "uploading") {
      return "Cancel";
    }

    if (status === "finalizing") {
      return "Creating...";
    }

    if (status === "cancelling") {
      return "Cancelling...";
    }

    return "Remove";
  }

  return (
    <section className="space-y-5">
      {/* Header */}
      <div className="flex items-center justify-between gap-3">
        <div>
          <h2 className="text-xl font-semibold">
            Dataset files
          </h2>

          <p className="mt-1 text-sm text-muted">
            Select the files you want to include in your dataset.
          </p>
        </div>

        <span className="rounded-full bg-canvas px-3 py-1.5 text-xs font-medium text-muted">
          {selectedFiles.length}/{MAX_FILES} files
        </span>
      </div>

      {/* Hidden file input */}
      <input
        ref={inputRef}
        type="file"
        multiple
        accept={ACCEPTED_FORMATS}
        className="hidden"
        disabled={selectionBlocked}
        onChange={handleFileSelection}
      />

      {/* Drag and drop area */}
      <div
        role="button"
        tabIndex={selectionBlocked ? -1 : 0}
        aria-label="Select dataset files"
        aria-disabled={selectionBlocked}
        aria-describedby="file-uploader-help"
        onClick={openFilePicker}
        onKeyDown={handleDropZoneKeyDown}
        onDragEnter={handleDragEnter}
        onDragOver={handleDragOver}
        onDragLeave={handleDragLeave}
        onDrop={handleDrop}
        className={`
          flex min-h-52 flex-col items-center justify-center
          rounded-xl border-2 border-dashed p-6 text-center
          transition-colors
          ${
            selectionBlocked
              ? "cursor-not-allowed border-border opacity-50"
              : isDragging
                ? "cursor-pointer border-brand-500 bg-brand-50"
                : "cursor-pointer border-border hover:border-brand-500 hover:bg-canvas"
          }
        `}
      >
        <div className="flex size-14 items-center justify-center rounded-2xl bg-brand-50 text-brand-700">
          <span className="text-2xl" aria-hidden="true">
            ↑
          </span>
        </div>

        <p className="mt-4 font-semibold">
          Drag and drop your files here
        </p>

        <p className="mt-1 text-sm text-muted">
          or click to browse your computer
        </p>

        <p className="mt-3 text-xs text-muted">
          CSV, TSV, XLS, XLSX, JSON and JSONL
        </p>
      </div>

      {/* Upload instructions */}
      <p
        id="file-uploader-help"
        className="text-xs text-muted"
      >
        {remainingSlots === 0
          ? `You have reached the maximum of ${MAX_FILES} files per version.`
          : selectionBlocked
            ? "File selection is temporarily unavailable."
            : `You can add up to ${remainingSlots} more files to this version.`
        }
      </p>

      <p className="text-xs text-muted">
        The backend enforces the maximum file size and validates
        the actual file content.
      </p>

      {/* General error */}
      {error && (
        <p
          role="alert"
          className="rounded-lg bg-red-50 px-4 py-3 text-sm text-red-700"
        >
          {error}
        </p>
      )}

      {/* Selected files */}
      {uploads.length > 0 && (
        <div className="space-y-3">
          <h3 className="text-sm font-semibold">
            Selected files
          </h3>

          {uploads.map((item) => {
            const progress = Math.min(
              100,
              Math.max(0, item.progress),
            );

            const canCancel =
              item.status === "starting" ||
              item.status === "uploading";

            const cannotRemove =
              disabled ||
              item.status === "cancelling" ||
              item.status === "finalizing";

            const showProgress = [
              "uploading",
              "uploaded",
              "finalizing",
              "completed",
            ].includes(item.status);

            return (
              <article
                key={item.id}
                className="rounded-xl border border-border p-4"
              >
                <div className="flex items-start gap-3">
                  {/* File icon */}
                  <div className="flex size-11 shrink-0 items-center justify-center rounded-lg bg-canvas text-xs font-bold text-muted">
                    {fileIcon(item.file.name)}
                  </div>

                  {/* File information */}
                  <div className="min-w-0 flex-1">
                    <p className="break-all text-sm font-semibold">
                      {item.file.name}
                    </p>

                    <p className="mt-1 text-xs text-muted">
                      {formatFileSize(item.file.size)}
                    </p>

                    <p
                      className={`mt-2 text-xs font-medium ${statusColor(item.status)}`}
                      aria-live="polite"
                    >
                      {statusLabel(item.status)}
                    </p>
                  </div>

                  {/* Remove / cancel button */}
                  <button
                    type="button"
                    disabled={cannotRemove}
                    onClick={() => {
                      void handleRemove(item.id);
                    }}
                    className="
                      rounded-lg px-3 py-2 text-xs font-semibold
                      text-muted transition
                      hover:bg-canvas hover:text-red-600
                      disabled:cursor-not-allowed disabled:opacity-50
                    "
                    aria-label={`${canCancel ? "Cancel" : "Remove"} ${item.file.name}`}
                  >
                    {getRemoveButtonLabel(item.status)}
                  </button>
                </div>

                {/* Upload progress */}
                {showProgress && (
                  <div className="mt-4 space-y-2">
                    <div className="h-1.5 overflow-hidden rounded-full bg-surface-tertiary">
                      <div
                        className={`
                          h-full rounded-full transition-[width]
                          ${
                            item.status === "completed"
                              ? "bg-green-600"
                              : "bg-brand-600"
                          }
                        `}
                        style={{ width: `${progress}%` }}
                      />
                    </div>

                    <div className="flex justify-between text-xs text-muted">
                      <span>
                        {formatFileSize(item.uploadedBytes)} /{" "}
                        {formatFileSize(item.file.size)}
                      </span>

                      <span>
                        {Math.round(progress)}%
                      </span>
                    </div>
                  </div>
                )}

                {/* Individual file error */}
                {item.error && (
                  <p
                    role="alert"
                    className="mt-3 text-xs text-red-600"
                  >
                    {item.error}
                  </p>
                )}
              </article>
            );
          })}
        </div>
      )}
    </section>
  );
}

export default FileUploader;