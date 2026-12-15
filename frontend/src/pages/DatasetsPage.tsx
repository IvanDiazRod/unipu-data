
import { useState } from "react";

import Card from "../components/ui/Card";
import Badge from "../components/ui/Badge";

import { useDatasets } from "../hooks/useDatasets";
import type { DatasetVisibility } from "../types/api";

const PER_PAGE = 20;

const visibilityLabels: Record<DatasetVisibility, string> = {
  public: "Public",
  domain: "UNIPU community",
  private: "Private",
};

const visibilityStyles: Record<DatasetVisibility, string> = {
  public: "bg-green-100 text-green-700",
  domain: "bg-blue-100 text-blue-700",
  private: "bg-slate-100 text-slate-700",
};

const dateFormatter = new Intl.DateTimeFormat(undefined, {
  dateStyle: "medium",
});

function DatasetsPage() {
  const [page, setPage] = useState(1);

  const {
    data,
    isPending,
    isError,
    isFetching,
    error,
  } = useDatasets(page, PER_PAGE);

  const totalPages = data
    ? Math.max(1, Math.ceil(data.total / data.per_page))
    : 1;

  return (
    <section className="space-y-8">

      {/* Page heading */}
      <div>
        <p className="text-sm font-semibold uppercase tracking-widest text-brand-600">
          Repository
        </p>

        <h1 className="mt-2 text-3xl font-bold tracking-tight">
          Explore datasets
        </h1>

        <p className="mt-3 text-muted">
          Browse and discover research datasets from the university.
        </p>
      </div>

      {/* Catalogue information */}
      {data && !isError && (
        <div className="flex flex-col justify-between gap-2 sm:flex-row sm:items-center">

          <p className="text-sm text-muted">
            {data.total} {data.total === 1 ? "dataset" : "datasets"} available
          </p>

          {isFetching && (
            <p
              role="status"
              className="text-xs text-brand-600"
            >
              Updating catalogue...
            </p>
          )}

        </div>
      )}

      {/* Loading state */}
      {isPending && (
        <Card className="flex min-h-52 flex-col items-center justify-center text-center">

          <div
            className="size-8 animate-spin rounded-full border-4 border-brand-100 border-t-brand-600"
            aria-hidden="true"
          />

          <p
            role="status"
            className="mt-4 font-medium"
          >
            Loading datasets...
          </p>

          <p className="mt-2 text-sm text-muted">
            Retrieving the repository catalogue.
          </p>

        </Card>
      )}

      {/* Error state */}
      {isError && (
        <Card className="flex min-h-52 flex-col items-center justify-center text-center">

          <div className="flex size-12 items-center justify-center rounded-full bg-red-50 text-red-600">
            <span className="text-xl font-bold" aria-hidden="true">
              !
            </span>
          </div>

          <h2 className="mt-4 font-semibold">
            Unable to load datasets
          </h2>

          <p
            role="alert"
            className="mt-2 max-w-lg text-sm text-muted"
          >
            {error.message}
          </p>

        </Card>
      )}

      {/* Dataset results */}
      {data && !isError && data.items.length > 0 && (
        <>
          <div className="grid gap-4 md:grid-cols-2">

            {data.items.map((dataset) => (
              <Card
                key={dataset.id}
                className="flex flex-col gap-4 transition-colors hover:border-brand-500"
              >

                <div className="flex items-start justify-between gap-3">

                  <div className="min-w-0">
                    <p className="text-xs font-medium text-muted">
                      Dataset
                    </p>

                    <h2 className="mt-2 break-words text-lg font-semibold">
                      {dataset.title}
                    </h2>
                  </div>

                  <Badge
                    className={visibilityStyles[dataset.visibility]}
                  >
                    {visibilityLabels[dataset.visibility]}
                  </Badge>

                </div>

                <p className="text-sm leading-6 text-muted">
                  {dataset.description || "No description available."}
                </p>

                <div className="mt-auto flex flex-wrap items-center justify-between gap-2 border-t border-border pt-4">

                  <span className="text-xs font-medium text-brand-600">
                    /{dataset.slug}
                  </span>

                  <span className="text-xs text-muted">
                    Updated {dateFormatter.format(new Date(dataset.updated_at))}
                  </span>

                </div>

              </Card>
            ))}

          </div>

          {/* Pagination */}
          <div
            className="flex flex-col items-center justify-between gap-4 border-t border-border pt-6 sm:flex-row"
            aria-label="Dataset pagination"
          >

            <p className="text-sm text-muted">
              Page {page} of {totalPages}
            </p>

            <div className="flex gap-2">

              <button
                type="button"
                onClick={() => setPage((current) => Math.max(1, current - 1))}
                disabled={page === 1 || isFetching}
                className="rounded-lg border border-border px-4 py-2 text-sm font-medium transition-colors hover:bg-canvas disabled:cursor-not-allowed disabled:opacity-40"
              >
                Previous
              </button>

              <button
                type="button"
                onClick={() => setPage((current) => Math.min(totalPages, current + 1))}
                disabled={page >= totalPages || isFetching}
                className="rounded-lg border border-border px-4 py-2 text-sm font-medium transition-colors hover:bg-canvas disabled:cursor-not-allowed disabled:opacity-40"
              >
                Next
              </button>

            </div>

          </div>
        </>
      )}

      {/* Empty state */}
      {data && !isError && data.items.length === 0 && (
        <Card className="flex min-h-52 flex-col items-center justify-center text-center">

          <div className="flex size-12 items-center justify-center rounded-xl bg-brand-50 text-brand-600">
            <svg
              xmlns="http://www.w3.org/2000/svg"
              width="25"
              height="25"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.7"
              strokeLinecap="round"
              strokeLinejoin="round"
              aria-hidden="true"
            >
              <rect x="3" y="4" width="18" height="16" rx="2" />
              <path d="M3 10h18M9 4v16" />
            </svg>
          </div>

          <h2 className="mt-4 text-lg font-semibold">
            No datasets available yet
          </h2>

          <p className="mt-2 max-w-lg text-sm leading-6 text-muted">
            There are currently no datasets visible to this visitor.
            Public datasets will appear here once they are published.
          </p>

        </Card>
      )}

    </section>
  );
}

export default DatasetsPage;