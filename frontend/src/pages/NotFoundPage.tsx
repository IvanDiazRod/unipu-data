import { Link } from "react-router";

function NotFoundPage() {
  return (
    <section className="flex min-h-[50vh] flex-col items-center justify-center text-center">

      <h1 className="text-7xl font-bold tracking-tight text-blue-600">
        404
      </h1>

      <h2 className="mt-4 text-2xl font-semibold">
        Page not found
      </h2>

      <p className="mt-3 text-slate-500">
        The page you are looking for does not exist.
      </p>

      <Link
        to="/"
        className="mt-6 rounded-xl bg-slate-900 px-5 py-3 font-medium text-white transition-colors hover:bg-slate-700"
      >
        Return home
      </Link>

    </section>
  );
}

export default NotFoundPage;