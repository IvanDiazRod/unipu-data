
import { useEffect, useState } from "react";
import type { KeyboardEvent } from "react";
import { Link } from "react-router";

import Card from "../components/ui/Card";
import FileUploader from "../components/datasets/FileUploader";

import { useAuth } from "../hooks/useAuth";
import { useCategories } from "../hooks/useCategories";
import { useTags } from "../hooks/useTags";
import { useUpload } from "../hooks/useUpload";

import {
  changeDatasetVisibility,
  createDataset,
} from "../services/api";

import type {
  DatasetCreateRequest,
  DatasetVersion,
  DatasetVisibility,
} from "../types/api";

const MAX_TAGS = 10;
const MAX_TAG_LENGTH = 30;

const LICENSES: {
  value: DatasetCreateRequest["license"];
  label: string;
}[] = [
  { value: "cc0", label: "CC0 1.0" },
  { value: "cc_by_4_0", label: "CC BY 4.0" },
  { value: "cc_by_sa_4_0", label: "CC BY-SA 4.0" },
  { value: "cc_by_nc_4_0", label: "CC BY-NC 4.0" },
  { value: "odbl", label: "Open Database License (ODbL)" },
  { value: "mit", label: "MIT License" },
  { value: "other", label: "Other free license" },
  { value: "unknown", label: "Unknown" },
];

const VISIBILITIES: {
  value: DatasetVisibility;
  label: string;
  description: string;
}[] = [
  {
    value: "private",
    label: "Private",
    description: "Only you and authorized administrators can access it.",
  },
  {
    value: "domain",
    label: "University",
    description: "Available to authenticated university community members.",
  },
  {
    value: "public",
    label: "Public",
    description: "Available to everyone, including anonymous visitors.",
  },
];

type Step = 1 | 2 | 3;

const STEPS = [
  { number: 1 as Step, label: "Files" },
  { number: 2 as Step, label: "Metadata" },
  { number: 3 as Step, label: "Visibility & confirmation" },
];

function getErrorMessage(error: unknown): string {
  if (error instanceof Error) {
    return error.message;
  }

  return "An unexpected error occurred.";
}

function CreateDatasetPage() {
  const { user } = useAuth();

  // ---------------------------------------------------------------------------
  // Queries and upload service
  // ---------------------------------------------------------------------------

  const categoriesQuery = useCategories();

  const {
    uploads,
    error: uploadError,
    addFiles,
    removeFile,
    uploadAll,
  } = useUpload();

  // ---------------------------------------------------------------------------
  // Wizard state
  // ---------------------------------------------------------------------------

  const [step, setStep] = useState<Step>(1);
  const [stepError, setStepError] = useState<string | null>(null);

  // ---------------------------------------------------------------------------
  // Metadata
  // ---------------------------------------------------------------------------

  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [longDescription, setLongDescription] = useState("");

  const [license, setLicense] =
    useState<DatasetCreateRequest["license"]>("cc0");

  const [licenseOther, setLicenseOther] = useState("");
  const [sourceUrl, setSourceUrl] = useState("");
  const [categoryId, setCategoryId] = useState("");

  // ---------------------------------------------------------------------------
  // Tags
  // ---------------------------------------------------------------------------

  const [tags, setTags] = useState<string[]>([]);
  const [tagInput, setTagInput] = useState("");
  const [debouncedTagInput, setDebouncedTagInput] = useState("");
  const [tagFeedback, setTagFeedback] = useState<string | null>(null);

  useEffect(() => {
    const timeout = window.setTimeout(() => {
      setDebouncedTagInput(tagInput.trim().toLowerCase());
    }, 250);

    return () => window.clearTimeout(timeout);
  }, [tagInput]);

  const tagsQuery = useTags(debouncedTagInput);

  const suggestions = (tagsQuery.data?.items ?? []).filter(
    (suggestion) => !tags.includes(suggestion),
  );

  // ---------------------------------------------------------------------------
  // Publication configuration
  // ---------------------------------------------------------------------------

  const [visibility, setVisibility] =
    useState<DatasetVisibility>("private");

  const [legalBasisConfirmed, setLegalBasisConfirmed] = useState(false);
  const [versionNote, setVersionNote] = useState("");

  // ---------------------------------------------------------------------------
  // Publication lifecycle
  // ---------------------------------------------------------------------------

  const [datasetId, setDatasetId] = useState<string | null>(null);
  const [completedVersion, setCompletedVersion] =
    useState<DatasetVersion | null>(null);

  const [isPublishing, setIsPublishing] = useState(false);
  const [published, setPublished] = useState(false);
  const [publishError, setPublishError] = useState<string | null>(null);

  const selectedFiles = uploads.filter(
    (item) => item.status !== "cancelled",
  );

  const fileSelectionValid =
    selectedFiles.length > 0 &&
    selectedFiles.every((item) => item.status !== "failed");

  const metadataValid =
    title.trim().length >= 5 &&
    title.trim().length <= 120 &&
    description.length <= 300 &&
    longDescription.length <= 20_000 &&
    (license !== "other" || licenseOther.trim().length > 0);

  // ---------------------------------------------------------------------------
  // Tags
  // ---------------------------------------------------------------------------

  function addTag(value: string) {
    const normalized = value.trim().toLowerCase();

    if (!normalized) return;

    if (normalized.length > MAX_TAG_LENGTH) {
      setTagFeedback(
        `Tags cannot exceed ${MAX_TAG_LENGTH} characters.`,
      );
      return;
    }

    if (tags.includes(normalized)) {
      setTagFeedback("This tag has already been added.");
      return;
    }

    if (tags.length >= MAX_TAGS) {
      setTagFeedback(`You can add at most ${MAX_TAGS} tags.`);
      return;
    }

    setTags((current) => [...current, normalized]);
    setTagInput("");
    setDebouncedTagInput("");
    setTagFeedback(null);
  }

  function removeTag(tag: string) {
    setTags((current) => current.filter((item) => item !== tag));
  }

  function handleTagInputKeyDown(
    event: KeyboardEvent<HTMLInputElement>,
  ) {
    if (event.key === "Enter") {
      event.preventDefault();
      addTag(tagInput);
    }
  }

  // ---------------------------------------------------------------------------
  // Wizard navigation
  // ---------------------------------------------------------------------------

  function continueFromFiles() {
    setStepError(null);

    if (selectedFiles.length === 0) {
      setStepError("Select at least one file before continuing.");
      return;
    }

    if (!fileSelectionValid) {
      setStepError(
        "Remove files with errors before continuing.",
      );
      return;
    }

    setStep(2);
  }

  function continueFromMetadata() {
    setStepError(null);

    if (!metadataValid) {
      setStepError(
        "Check the title, description and license information.",
      );
      return;
    }

    setStep(3);
  }

  function goBack() {
    setStepError(null);
    setPublishError(null);

    if (step === 3 && !datasetId) {
      setStep(2);
    } else if (step === 2) {
      setStep(1);
    }
  }

  // ---------------------------------------------------------------------------
  // Final publication
  // ---------------------------------------------------------------------------

  async function handlePublish() {
    if (isPublishing || published) return;

    if (!legalBasisConfirmed) {
      setPublishError(
        "You must confirm that you have a legal basis for any personal data.",
      );
      return;
    }

    if (selectedFiles.length === 0) {
      setPublishError("At least one file is required.");
      return;
    }

    setIsPublishing(true);
    setPublishError(null);

    try {
      // 1. Create the dataset only once.
      let currentDatasetId = datasetId;

      if (!currentDatasetId) {
        const payload: DatasetCreateRequest = {
          title: title.trim(),
          description: description.trim(),
          long_description_md: longDescription,
          license,
          license_other:
            license === "other" ? licenseOther.trim() : undefined,
          source_url: sourceUrl.trim() || undefined,
          category_id: categoryId || undefined,
          tags,
          visibility,
          personal_data_legal_basis_confirmed: true,
        };

        const created = await createDataset(payload);

        currentDatasetId = created.id;
        setDatasetId(created.id);
      }

      // 2. Upload and finalize only if the first version
      //    has not already been created.
      let version = completedVersion;

      if (!version) {
        version = await uploadAll(
          currentDatasetId,
          versionNote.trim(),
        );

        setCompletedVersion(version);
      }

      // 3. Apply the requested visibility after the version exists.
      //    If this request fails, a retry will not upload the files again.
      if (visibility !== "private") {
        await changeDatasetVisibility(
          currentDatasetId,
          visibility,
        );
      }

      setPublished(true);
      setPublishError(null);
    } catch (error) {
      setPublishError(getErrorMessage(error));
    } finally {
      setIsPublishing(false);
    }
  }

  // ---------------------------------------------------------------------------
  // Success screen
  // ---------------------------------------------------------------------------

  if (published && completedVersion) {
    return (
      <section className="space-y-8">
        <div>
          <p className="text-sm font-semibold uppercase tracking-widest text-brand-600">
            Repository
          </p>

          <h1 className="mt-2 text-3xl font-bold tracking-tight">
            Dataset published
          </h1>
        </div>

        <Card className="mx-auto max-w-2xl space-y-5 text-center">
          <div className="mx-auto flex size-16 items-center justify-center rounded-full bg-green-50 text-3xl text-green-700">
            ✓
          </div>

          <h2 className="text-2xl font-bold">
            Your dataset is ready!
          </h2>

          <p className="text-sm leading-6 text-muted">
            Your dataset and its first version have been created successfully.
          </p>

          <div className="rounded-lg border border-border p-4 text-left">
            <p className="text-sm font-semibold">{title}</p>

            <p className="mt-2 text-xs text-muted">
              Version {completedVersion.number}
            </p>

            <p className="mt-1 text-xs text-muted">
              {completedVersion.files.length} files ·{" "}
              {completedVersion.total_bytes.toLocaleString()} bytes
            </p>

            <p className="mt-2 text-xs text-muted">
              Visibility: {visibility}
            </p>
          </div>

          <Link
            to="/datasets"
            className="inline-flex rounded-lg bg-brand-600 px-6 py-3 text-sm font-semibold text-white transition hover:bg-brand-700"
          >
            Back to datasets
          </Link>
        </Card>
      </section>
    );
  }

  // ---------------------------------------------------------------------------
  // Main wizard
  // ---------------------------------------------------------------------------

  return (
    <section className="space-y-8">
      <div>
        <p className="text-sm font-semibold uppercase tracking-widest text-brand-600">
          Repository
        </p>

        <h1 className="mt-2 text-3xl font-bold tracking-tight">
          Publish a dataset
        </h1>

        <p className="mt-3 text-muted">
          Share your research data with the university community.
        </p>

        <p className="mt-2 text-sm text-muted">
          Welcome, {user?.display_name || user?.handle || "researcher"}.
        </p>
      </div>

      <Card className="mx-auto max-w-3xl space-y-8">
        {/* Step indicator */}
        <nav
          aria-label="Dataset publication steps"
          className="grid grid-cols-3 gap-2"
        >
          {STEPS.map((item) => {
            const active = step === item.number;
            const completed = step > item.number;

            const navigationDisabled =
              isPublishing ||
              item.number > step ||
              Boolean(completedVersion) ||
              (Boolean(datasetId) && item.number === 2);

            return (
              <button
                key={item.number}
                type="button"
                disabled={navigationDisabled}
                onClick={() => {
                  setStep(item.number);
                  setStepError(null);
                }}
                className={`rounded-lg px-2 py-3 text-xs font-semibold transition sm:text-sm ${
                  active
                    ? "bg-brand-600 text-white"
                    : completed
                      ? "bg-brand-50 text-brand-700"
                      : "bg-canvas text-muted"
                } disabled:cursor-not-allowed`}
              >
                <span className="block text-base">
                  {completed ? "✓" : item.number}
                </span>

                <span className="mt-1 block">
                  {item.label}
                </span>
              </button>
            );
          })}
        </nav>

        {datasetId && !completedVersion && (
          <div className="rounded-lg border border-border bg-canvas p-4">
            <p className="text-sm font-semibold">
              Publication in progress
            </p>

            <p className="mt-1 text-xs leading-5 text-muted">
              Your dataset has already been created privately.
              Its metadata is saved. You can still manage its files
              before finalizing the first version.
            </p>
          </div>
        )}

        {/* ---------------------------------------------------------------- */}
        {/* STEP 1 - FILES */}
        {/* ---------------------------------------------------------------- */}

        {step === 1 && (
          <div className="space-y-6">
            <div>
              <h2 className="text-xl font-semibold">
                Upload your files
              </h2>

              <p className="mt-2 text-sm leading-6 text-muted">
                Select the files that will make up your first dataset version.
                You can upload up to 20 files.
              </p>
            </div>

            <FileUploader
              uploads={uploads}
              onFilesSelected={addFiles}
              onRemove={removeFile}
              disabled={Boolean(completedVersion)}
              selectionDisabled={
                isPublishing ||
                Boolean(completedVersion)
              }
              error={uploadError || stepError}
            />

            <div className="flex justify-end">
              <button
                type="button"
                disabled={!fileSelectionValid}
                onClick={continueFromFiles}
                className="rounded-lg bg-brand-600 px-6 py-3 text-sm font-semibold text-white transition hover:bg-brand-700 disabled:cursor-not-allowed disabled:opacity-50"
              >
                Continue to metadata
              </button>
            </div>
          </div>
        )}

        {/* ---------------------------------------------------------------- */}
        {/* STEP 2 - METADATA */}
        {/* ---------------------------------------------------------------- */}

        {step === 2 && (
          <div className="space-y-6">
            <div>
              <h2 className="text-xl font-semibold">
                Dataset metadata
              </h2>

              <p className="mt-2 text-sm leading-6 text-muted">
                Describe your dataset to help other researchers understand
                and discover your work.
              </p>
            </div>

            {/* Title */}
            <div className="space-y-2">
              <label
                htmlFor="dataset-title"
                className="block text-sm font-medium"
              >
                Dataset title <span className="text-red-600">*</span>
              </label>

              <input
                id="dataset-title"
                type="text"
                value={title}
                onChange={(event) => setTitle(event.target.value)}
                minLength={5}
                maxLength={120}
                required
                placeholder="e.g. Cardiovascular Research 2026"
                className="w-full rounded-lg border border-border bg-background px-4 py-3 text-sm outline-none transition focus:border-brand-500 focus:ring-2 focus:ring-brand-500/20"
              />

              <p className="text-xs text-muted">
                {title.length}/120 characters. Minimum 5.
              </p>
            </div>

            {/* Short description */}
            <div className="space-y-2">
              <label
                htmlFor="dataset-description"
                className="block text-sm font-medium"
              >
                Short description
              </label>

              <textarea
                id="dataset-description"
                value={description}
                onChange={(event) => setDescription(event.target.value)}
                maxLength={300}
                rows={3}
                placeholder="Briefly explain what the dataset contains..."
                className="w-full resize-y rounded-lg border border-border bg-background px-4 py-3 text-sm outline-none transition focus:border-brand-500 focus:ring-2 focus:ring-brand-500/20"
              />

              <p className="text-xs text-muted">
                {description.length}/300 characters.
              </p>
            </div>

            {/* Long description */}
            <div className="space-y-2">
              <label
                htmlFor="dataset-long-description"
                className="block text-sm font-medium"
              >
                Detailed description
              </label>

              <textarea
                id="dataset-long-description"
                value={longDescription}
                onChange={(event) =>
                  setLongDescription(event.target.value)
                }
                maxLength={20_000}
                rows={6}
                placeholder="Provide additional context, methodology and information about your dataset..."
                className="w-full resize-y rounded-lg border border-border bg-background px-4 py-3 text-sm outline-none transition focus:border-brand-500 focus:ring-2 focus:ring-brand-500/20"
              />

              <p className="text-xs text-muted">
                Markdown supported. {longDescription.length}/20,000 characters.
              </p>
            </div>

            {/* License */}
            <div className="space-y-2">
              <label
                htmlFor="dataset-license"
                className="block text-sm font-medium"
              >
                License <span className="text-red-600">*</span>
              </label>

              <select
                id="dataset-license"
                value={license}
                onChange={(event) =>
                  setLicense(
                    event.target.value as DatasetCreateRequest["license"],
                  )
                }
                className="w-full rounded-lg border border-border bg-background px-4 py-3 text-sm outline-none focus:border-brand-500 focus:ring-2 focus:ring-brand-500/20"
              >
                {LICENSES.map((item) => (
                  <option key={item.value} value={item.value}>
                    {item.label}
                  </option>
                ))}
              </select>
            </div>

            {license === "other" && (
              <div className="space-y-2">
                <label
                  htmlFor="dataset-license-other"
                  className="block text-sm font-medium"
                >
                  License description <span className="text-red-600">*</span>
                </label>

                <input
                  id="dataset-license-other"
                  value={licenseOther}
                  onChange={(event) =>
                    setLicenseOther(event.target.value)
                  }
                  placeholder="Describe the license..."
                  className="w-full rounded-lg border border-border bg-background px-4 py-3 text-sm outline-none focus:border-brand-500 focus:ring-2 focus:ring-brand-500/20"
                />
              </div>
            )}

            {/* Source URL */}
            <div className="space-y-2">
              <label
                htmlFor="dataset-source"
                className="block text-sm font-medium"
              >
                Source URL
              </label>

              <input
                id="dataset-source"
                type="url"
                maxLength={2048}
                value={sourceUrl}
                onChange={(event) => setSourceUrl(event.target.value)}
                placeholder="https://example.org/research"
                className="w-full rounded-lg border border-border bg-background px-4 py-3 text-sm outline-none focus:border-brand-500 focus:ring-2 focus:ring-brand-500/20"
              />
            </div>

            {/* Category */}
            <div className="space-y-2">
              <label
                htmlFor="dataset-category"
                className="block text-sm font-medium"
              >
                Category
              </label>

              <select
                id="dataset-category"
                value={categoryId}
                onChange={(event) => setCategoryId(event.target.value)}
                disabled={categoriesQuery.isPending}
                className="w-full rounded-lg border border-border bg-background px-4 py-3 text-sm outline-none focus:border-brand-500 focus:ring-2 focus:ring-brand-500/20 disabled:opacity-60"
              >
                <option value="">
                  {categoriesQuery.isPending
                    ? "Loading categories..."
                    : "Select a category"}
                </option>

                {categoriesQuery.data?.items.map((category) => (
                  <option key={category.id} value={category.id}>
                    {category.name}
                  </option>
                ))}
              </select>

              {categoriesQuery.isError && (
                <div className="flex items-center justify-between gap-3 text-sm text-red-600">
                  <p>Could not load categories.</p>

                  <button
                    type="button"
                    onClick={() => categoriesQuery.refetch()}
                    className="font-semibold underline underline-offset-2"
                  >
                    Retry
                  </button>
                </div>
              )}
            </div>

            {/* Tags */}
            <div className="space-y-3">
              <div className="flex items-center justify-between">
                <label
                  htmlFor="dataset-tags"
                  className="text-sm font-medium"
                >
                  Tags
                </label>

                <span className="text-xs text-muted">
                  {tags.length}/{MAX_TAGS}
                </span>
              </div>

              {tags.length > 0 && (
                <div className="flex flex-wrap gap-2">
                  {tags.map((tag) => (
                    <span
                      key={tag}
                      className="inline-flex items-center gap-2 rounded-full bg-brand-50 px-3 py-1.5 text-sm font-medium text-brand-700"
                    >
                      {tag}

                      <button
                        type="button"
                        onClick={() => removeTag(tag)}
                        aria-label={`Remove ${tag}`}
                        className="font-bold hover:text-red-600"
                      >
                        ×
                      </button>
                    </span>
                  ))}
                </div>
              )}

              <input
                id="dataset-tags"
                type="text"
                value={tagInput}
                maxLength={MAX_TAG_LENGTH}
                disabled={tags.length >= MAX_TAGS}
                onChange={(event) => {
                  setTagInput(event.target.value);
                  setTagFeedback(null);
                }}
                onKeyDown={handleTagInputKeyDown}
                placeholder="Type a tag and press Enter..."
                className="w-full rounded-lg border border-border bg-background px-4 py-3 text-sm outline-none focus:border-brand-500 focus:ring-2 focus:ring-brand-500/20 disabled:opacity-60"
              />

              <p className="text-xs text-muted">
                Press Enter to add a tag. Maximum 30 characters per tag.
              </p>

              {tagFeedback && (
                <p role="alert" className="text-sm text-red-600">
                  {tagFeedback}
                </p>
              )}

              {debouncedTagInput && (
                <div className="overflow-hidden rounded-lg border border-border">
                  {tagsQuery.isPending && (
                    <p className="px-4 py-3 text-sm text-muted">
                      Searching suggestions...
                    </p>
                  )}

                  {tagsQuery.isError && (
                    <p role="alert" className="px-4 py-3 text-sm text-red-600">
                      Could not load tag suggestions.
                    </p>
                  )}

                  {!tagsQuery.isPending &&
                    !tagsQuery.isError &&
                    suggestions.length === 0 && (
                      <p className="px-4 py-3 text-sm text-muted">
                        No suggestions. Press Enter to add this tag.
                      </p>
                    )}

                  {suggestions.map((suggestion) => (
                    <button
                      key={suggestion}
                      type="button"
                      onClick={() => addTag(suggestion)}
                      className="block w-full border-b border-border px-4 py-3 text-left text-sm transition last:border-b-0 hover:bg-canvas"
                    >
                      {suggestion}
                    </button>
                  ))}
                </div>
              )}
            </div>

            <div className="flex justify-between gap-3 border-t border-border pt-5">
              <button
                type="button"
                onClick={goBack}
                className="rounded-lg border border-border px-5 py-3 text-sm font-semibold transition hover:bg-canvas"
              >
                Back
              </button>

              <button
                type="button"
                disabled={!metadataValid}
                onClick={continueFromMetadata}
                className="rounded-lg bg-brand-600 px-6 py-3 text-sm font-semibold text-white transition hover:bg-brand-700 disabled:cursor-not-allowed disabled:opacity-50"
              >
                Continue to visibility
              </button>
            </div>
          </div>
        )}

        {/* ---------------------------------------------------------------- */}
        {/* STEP 3 - VISIBILITY & CONFIRMATION */}
        {/* ---------------------------------------------------------------- */}

        {step === 3 && (
          <div className="space-y-6">
            <div>
              <h2 className="text-xl font-semibold">
                Visibility and confirmation
              </h2>

              <p className="mt-2 text-sm leading-6 text-muted">
                Choose who can access your dataset and review your
                publication before submitting it.
              </p>
            </div>

            {/* Visibility */}
            <fieldset className="space-y-3">
              <legend className="text-sm font-semibold">
                Dataset visibility
              </legend>

              {VISIBILITIES.map((option) => (
                <label
                  key={option.value}
                  className={`flex cursor-pointer gap-3 rounded-xl border p-4 transition ${
                    visibility === option.value
                      ? "border-brand-500 bg-brand-50"
                      : "border-border hover:bg-canvas"
                  }`}
                >
                  <input
                    type="radio"
                    name="dataset-visibility"
                    value={option.value}
                    checked={visibility === option.value}
                    onChange={() => setVisibility(option.value)}
                    disabled={Boolean(completedVersion)}
                    className="mt-1 accent-brand-600"
                  />

                  <span className="min-w-0">
                    <span className="block text-sm font-semibold">
                      {option.label}
                    </span>

                    <span className="mt-1 block text-xs leading-5 text-muted">
                      {option.description}
                    </span>
                  </span>
                </label>
              ))}
            </fieldset>

            {/* Version note */}
            <div className="space-y-2">
              <label
                htmlFor="version-note"
                className="block text-sm font-medium"
              >
                Initial version note
              </label>

              <textarea
                id="version-note"
                value={versionNote}
                onChange={(event) => setVersionNote(event.target.value)}
                maxLength={500}
                rows={3}
                disabled={Boolean(completedVersion)}
                placeholder="Optional notes about this first version..."
                className="w-full resize-y rounded-lg border border-border bg-background px-4 py-3 text-sm outline-none focus:border-brand-500 focus:ring-2 focus:ring-brand-500/20 disabled:opacity-60"
              />

              <p className="text-xs text-muted">
                {versionNote.length}/500 characters.
              </p>
            </div>

            {/* Legal confirmation */}
            <div className="rounded-xl border border-border p-4">
              <label className="flex cursor-pointer items-start gap-3">
                <input
                  type="checkbox"
                  checked={legalBasisConfirmed}
                  onChange={(event) =>
                    setLegalBasisConfirmed(event.target.checked)
                  }
                  className="mt-1 size-4 accent-brand-600"
                />

                <span>
                  <span className="block text-sm font-semibold">
                    Legal basis confirmation
                    <span className="ml-1 text-red-600">*</span>
                  </span>

                  <span className="mt-1 block text-sm leading-6 text-muted">
                    I confirm that I have the legal basis required
                    to share any personal data included in this dataset.
                  </span>
                </span>
              </label>
            </div>

            {/* Publication summary */}
            <div className="rounded-xl bg-canvas p-4 space-y-3">
              <h3 className="text-sm font-semibold">
                Publication summary
              </h3>

              <div className="flex justify-between gap-3 text-sm">
                <span className="text-muted">Title</span>
                <span className="text-right font-medium">{title}</span>
              </div>

              <div className="flex justify-between gap-3 text-sm">
                <span className="text-muted">Files</span>
                <span className="font-medium">{selectedFiles.length}</span>
              </div>

              <div className="flex justify-between gap-3 text-sm">
                <span className="text-muted">License</span>
                <span className="text-right font-medium">
                  {LICENSES.find((item) => item.value === license)?.label}
                </span>
              </div>

              <div className="flex justify-between gap-3 text-sm">
                <span className="text-muted">Visibility</span>
                <span className="font-medium">{visibility}</span>
              </div>
            </div>

            {datasetId && !completedVersion && (
              <div className="rounded-lg border border-border p-4">
                <p className="text-sm font-semibold">
                  Dataset already created
                </p>

                <p className="mt-1 text-xs leading-5 text-muted">
                  The dataset is private while its first version is being
                  uploaded. Retrying will reuse the existing dataset.
                </p>
              </div>
            )}

            {completedVersion && !published && (
              <div className="rounded-lg border border-border bg-canvas p-4">
                <p className="text-sm font-semibold">
                  First version successfully created
                </p>

                <p className="mt-1 text-xs leading-5 text-muted">
                  The files do not need to be uploaded again.
                  You can retry applying the selected visibility.
                </p>
              </div>
            )}

            {publishError && (
              <div
                role="alert"
                className="rounded-lg border border-red-200 bg-red-50 p-4 text-sm text-red-700"
              >
                {publishError}
              </div>
            )}

            {uploadError && (
              <div
                role="alert"
                className="rounded-lg bg-red-50 p-4 text-sm text-red-700"
              >
                {uploadError}
              </div>
            )}

            <div className="flex flex-col-reverse justify-between gap-3 border-t border-border pt-5 sm:flex-row">
              <button
                type="button"
                onClick={goBack}
                disabled={isPublishing || Boolean(completedVersion)}
                className="rounded-lg border border-border px-5 py-3 text-sm font-semibold transition hover:bg-canvas disabled:opacity-50"
              >
                Back
              </button>

              <button
                type="button"
                onClick={() => void handlePublish()}
                disabled={
                  isPublishing ||
                  !legalBasisConfirmed ||
                  selectedFiles.length === 0
                }
                className="rounded-lg bg-brand-600 px-6 py-3 text-sm font-semibold text-white transition hover:bg-brand-700 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {isPublishing
                  ? "Publishing..."
                  : completedVersion
                    ? "Retry publication"
                    : datasetId
                      ? "Continue publication"
                      : "Publish dataset"}
              </button>
            </div>
          </div>
        )}

        {isPublishing && (
          <p
            role="status"
            aria-live="polite"
            className="text-center text-xs text-muted"
          >
            Please keep this page open while the publication is being processed.
          </p>
        )}
      </Card>
    </section>
  );
}

export default CreateDatasetPage;