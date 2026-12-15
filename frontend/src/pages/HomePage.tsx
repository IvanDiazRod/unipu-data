
import { Link } from "react-router";
import type { ReactNode } from "react";

import Button from "../components/ui/Button";
import Card from "../components/ui/Card";
import Badge from "../components/ui/Badge";

import { useApiMeta } from "../hooks/useApiMeta";

const categories = [
  {
    name: "Tabular data",
    description: "CSV, Excel and structured datasets",
    icon: "table",
  },
  {
    name: "Text data",
    description: "Documents and textual information",
    icon: "file-text",
  },
  {
    name: "Image datasets",
    description: "Images for research and analysis",
    icon: "image",
  },
  {
    name: "Geospatial data",
    description: "Coordinates and geographic information",
    icon: "map",
  },
];

function HomePage() {
  const {
    data: apiMeta,
    isPending,
    isError,
    isSuccess,
    error,
  } = useApiMeta();

  return (
    <div className="space-y-12">

      {/* Hero and search */}
      <section className="rounded-3xl bg-ink px-6 py-12 text-white sm:px-10 lg:px-14 lg:py-16">
        <div className="mx-auto max-w-3xl text-center">

          <Badge className="bg-brand-500/15 text-blue-200">
            University research repository
          </Badge>

          <h1 className="mt-6 text-4xl font-bold tracking-tight sm:text-5xl lg:text-6xl">
            Discover data.
            <br />
            <span className="text-blue-400">
              Unlock research.
            </span>
          </h1>

          <p className="mx-auto mt-6 max-w-2xl text-base leading-7 text-slate-300 sm:text-lg">
            Explore, analyse and share research datasets
            from the University of Pula community.
          </p>

          {/* Search field - backend integration pending */}
          <div className="mx-auto mt-9 flex max-w-2xl flex-col gap-3 rounded-2xl bg-white p-2 sm:flex-row">

            <div className="flex flex-1 items-center gap-3 px-3">
              <svg
                xmlns="http://www.w3.org/2000/svg"
                width="21"
                height="21"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
                strokeLinecap="round"
                strokeLinejoin="round"
                className="shrink-0 text-muted"
                aria-hidden="true"
              >
                <circle cx="11" cy="11" r="8" />
                <path d="m21 21-4.35-4.35" />
              </svg>

              <input
                type="search"
                placeholder="Search research datasets..."
                aria-label="Search research datasets"
                disabled
                className="w-full bg-transparent py-3 text-sm text-ink outline-none placeholder:text-muted disabled:cursor-not-allowed"
              />
            </div>

            <Button disabled className="shrink-0">
              Search
            </Button>

          </div>

          <p className="mt-3 text-xs text-slate-400">
            Dataset search will be available after API integration.
          </p>

        </div>
      </section>

      {/* Backend status */}
      <section>
        <Card className="space-y-5">

          <div className="flex flex-col justify-between gap-3 sm:flex-row sm:items-center">

            <div>
              <p className="text-sm font-semibold uppercase tracking-widest text-brand-600">
                System status
              </p>

              <h2 className="mt-2 text-2xl font-bold tracking-tight">
                Backend connection
              </h2>

              <p className="mt-2 text-sm text-muted">
                Live information from the UNIPU Data API.
              </p>
            </div>

            {isPending && (
              <Badge className="bg-amber-100 text-amber-700">
                Connecting...
              </Badge>
            )}

            {isError && (
              <Badge className="bg-red-100 text-red-700">
                Connection failed
              </Badge>
            )}

            {isSuccess && (
              <Badge className="bg-green-100 text-green-700">
                Connected
              </Badge>
            )}

          </div>

          {isPending && (
            <p role="status" className="text-sm text-muted">
              Contacting the backend server...
            </p>
          )}

          {isError && (
            <div
              role="alert"
              className="rounded-xl bg-red-50 p-4"
            >
              <p className="font-medium text-red-700">
                Unable to retrieve backend information.
              </p>

              <p className="mt-1 text-sm text-red-600">
                {error.message}
              </p>
            </div>
          )}

          {isSuccess && apiMeta && (
            <div className="grid gap-4 border-t border-border pt-5 sm:grid-cols-3">

              <div>
                <p className="text-xs font-semibold uppercase tracking-wider text-muted">
                  Service
                </p>

                <p className="mt-2 font-semibold text-ink">
                  {apiMeta.name}
                </p>
              </div>

              <div>
                <p className="text-xs font-semibold uppercase tracking-wider text-muted">
                  Version
                </p>

                <p className="mt-2 font-semibold text-ink">
                  {apiMeta.version}
                </p>
              </div>

              <div>
                <p className="text-xs font-semibold uppercase tracking-wider text-muted">
                  Environment
                </p>

                <p className="mt-2 font-semibold text-ink">
                  {apiMeta.environment}
                </p>
              </div>

            </div>
          )}

        </Card>
      </section>

      {/* Categories */}
      <section className="space-y-6">

        <div>
          <p className="text-sm font-semibold uppercase tracking-widest text-brand-600">
            Browse repository
          </p>

          <h2 className="mt-2 text-2xl font-bold tracking-tight">
            Explore by category
          </h2>

          <p className="mt-2 text-sm text-muted">
            Discover research data based on its format and content.
          </p>
        </div>

        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">

          {categories.map((category) => (
            <Card
              key={category.name}
              className="transition-colors hover:border-brand-500"
            >
              <div className="flex size-11 items-center justify-center rounded-xl bg-brand-50 text-brand-600">

                <CategoryIcon name={category.icon} />

              </div>

              <h3 className="mt-5 font-semibold">
                {category.name}
              </h3>

              <p className="mt-2 text-sm leading-6 text-muted">
                {category.description}
              </p>

            </Card>
          ))}

        </div>
      </section>

      {/* Recently updated */}
      <section className="space-y-5">

        <div className="flex items-center justify-between gap-4">

          <div>
            <h2 className="text-2xl font-bold tracking-tight">
              Recently updated
            </h2>

            <p className="mt-2 text-sm text-muted">
              Discover the latest research contributions.
            </p>
          </div>

          <Link
            to="/datasets"
            className="text-sm font-semibold text-brand-600 hover:text-brand-700"
          >
            View all
          </Link>

        </div>

        <Card className="flex min-h-40 flex-col items-center justify-center text-center">

          <p className="font-medium">
            No datasets available yet
          </p>

          <p className="mt-2 text-sm text-muted">
            Recently updated datasets will appear here.
          </p>

        </Card>
      </section>

      {/* Most downloaded */}
      <section className="space-y-5">

        <div>
          <h2 className="text-2xl font-bold tracking-tight">
            Most downloaded
          </h2>

          <p className="mt-2 text-sm text-muted">
            Explore the most popular datasets in the repository.
          </p>
        </div>

        <Card className="flex min-h-40 flex-col items-center justify-center text-center">

          <p className="font-medium">
            No downloads yet
          </p>

          <p className="mt-2 text-sm text-muted">
            Popular datasets will appear here.
          </p>

        </Card>
      </section>

    </div>
  );
}

function CategoryIcon({ name }: { name: string }) {
  const paths: Record<string, ReactNode> = {
    table: (
      <>
        <rect x="3" y="4" width="18" height="16" rx="2" />
        <path d="M3 10h18M9 4v16M15 4v16" />
      </>
    ),

    "file-text": (
      <>
        <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
        <path d="M14 2v6h6M8 13h8M8 17h8" />
      </>
    ),

    image: (
      <>
        <rect x="3" y="3" width="18" height="18" rx="2" />
        <circle cx="8.5" cy="8.5" r="1.5" />
        <path d="m21 15-5-5L5 21" />
      </>
    ),

    map: (
      <>
        <path d="m3 6 6-3 6 3 6-3v15l-6 3-6-3-6 3z" />
        <path d="M9 3v15M15 6v15" />
      </>
    ),
  };

  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      width="23"
      height="23"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.7"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {paths[name]}
    </svg>
  );
}

export default HomePage;