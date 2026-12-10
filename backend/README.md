# UNIPU Data: backend core (pure logic)

Four self-contained building blocks, all plain Python with no web framework, database or queue, so they
can be tested on their own and plugged into the API and the worker later:

* `app/profiling/`: **column type detection (F14)**, **summary statistics (F15)**, **automatic chart
  data (F16)**, **correlation matrix (F17)** and **data quality report (F18)**, called by the Celery
  profiling worker.
* `app/permissions/`: **who may see or change a dataset (F02, F04)**, called by every API endpoint and
  every listing. See "Permissions" below.
* `app/accounts/`: **role changes, quotas by role and the last-admin rule (F03)**. See "Accounts" below.
* `app/ingest/`: **reading CSV, TSV, Excel and JSON files** with encoding and delimiter detection, content
  checks, and uniform sampling above 1,000,000 rows. See "File loader" below.

Specification: `UNIPU Data: Software Requirements Specification`, sections 6.3 and 6.4, plus
Appendices A and B of the project plan.

## Run the tests

```bash
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest                 # fast suite (all four blocks)
pytest -m slow -s      # performance check: 500,000 rows x 10 columns (~48 MB as CSV)
pytest --cov=app --cov-report=term-missing
ruff check .
```

Tested with Python 3.12, pandas 3.0.2, NumPy 2.4.4 and SciPy 1.17.1. The `pandas>=3` pin is
deliberate: the code was not run against pandas 2.x.

## Use it

```python
import pandas as pd
from app.profiling import profile_table, summary_csv

# Read CSV cells as text so that nothing is converted before type detection:
df = pd.read_csv("data.csv", dtype=str, keep_default_na=False)

profile = profile_table(df, overrides={"zip": "text"})     # overrides come from the data dictionary (F11)
document = profile.to_dict()                                # JSON-safe: store it as `stats_json`
csv_text = summary_csv(profile, significant_digits=4)       # downloadable summary table (FR-15.1)
charts = profile.charts_dict()                              # JSON-safe: store it as `charts_json` (FR-16.2)
row = profile.to_profile_row()                              # {stats_json, charts_json, quality_score}: the Profile row
```

`profile_table` computes everything by default; pass `charts=False`, `correlation=False` or `quality=False`
to skip a part.

Read CSV files with `dtype=str, keep_default_na=False`: blank cells are then treated as missing by
the profiler, and values such as `NA` (Namibia) are not silently turned into missing values.
Excel, JSON and Parquet tables can be passed with their native dtypes.

## Modules

| Module | Responsibility |
|---|---|
| `config.py` | `ColumnType` and every SRS threshold in one `ProfilingConfig` |
| `parsing.py` | text -> boolean / number (decimal comma, thousands separators) / date (ISO, `dd.mm.yyyy`, ...) |
| `detection.py` | ordered type decision (Appendix A), native dtypes, owner overrides, sampling |
| `stats.py` | per-type statistics and whole-table statistics |
| `charts.py` | automatic chart data per column type (histogram, box plot, bar, timeline), with a table view |
| `correlation.py` | Pearson and Spearman matrices, strong-correlation lists (F17) |
| `quality.py` | the eight warnings and the 0-100 score with its weights (F18) |
| `profile.py` | `profile_table` / `profile_column`, JSON-safe `to_dict()` |
| `export.py` | summary table, 4 significant digits, CSV formula-injection guard |

## Decisions and interpretations (to confirm with the supervisor)

* **Detection order**: Boolean, numbers (Identifier, Latitude/Longitude, Integer, Float), Datetime,
  text identifier, Text, Categorical, high-cardinality Categorical fallback (G6).
* **Integer vs Float is decided by value**: `80.0` and `1e3` are integers because every value is whole.
* **Boolean** needs one consistent vocabulary; `1/0` needs both values present, so a column of only
  `1`s is an Integer.
* **Identifier**: unique in every row (no missing cells) and named like `id`, `key`, `code`
  (also `uuid`, `guid`), or a row counter (1, 2, 3, ... or 0, 1, 2, ... in file order). A column of
  years (2000, 2001, ...) is *not* a counter.
* **Leading zeros**: a column where more than 5 % of values look like `01234` of constant length
  stays text, so postcodes keep their zeros.
* **Ambiguous numbers**: `1,234` is read as 1234 and `3,14` as 3.14: the reading that matches more
  values of the column wins, and a tie goes to dot-decimal.
* **Ambiguous dates**: `a/b/yyyy` is month-first unless a first field exceeds 12; `a.b.yyyy` and
  `a-b-yyyy` are day-first unless a second field exceeds 12. Timezone-aware ISO values are converted
  to UTC.
* **Statistics definitions**: the ones pandas uses (sample standard deviation, linear quartiles,
  bias-corrected skewness and excess kurtosis). They equal SciPy's `bias=False` versions.
* **Statistics on valid values**: missing and invalid cells are excluded and reported
  (`missing_count`, `invalid_count`). Infinite values give `None` statistics.
* **Detection on a sample**: columns above 100,000 non-missing values are detected on a
  deterministic sample; the whole column is then parsed with the chosen type.
* **Sampling of tables above 1,000,000 rows (SRS 6.1)** is the job of the worker, not of this module.

## Known limits

* Dates without a four-digit year, month names (`5 March 2021`) and Excel serial numbers are not
  recognised as dates.
* Thousands separators written as spaces (`1 000`) are not recognised as numbers.
* Detection rules follow the SRS literally: a short table with more than 50 % unique values in a text
  column is `text` even if it has few rows (see `ProfilingConfig` to adjust the thresholds).


---

# Automatic charts (`app/profiling/charts.py`, F16)

The worker precomputes the data of every chart (FR-16.2); the browser never loads the dataset. This
module only produces **data**, small and bounded: at most 50 histogram bins, 21 bars, 200 outliers and
about 500 timeline points per chart (about 3 KB per column, 32 KB for 10 columns of a 500,000-row table).
The interface turns it into an ECharts option and adds tooltips, zoom and PNG/SVG export (FR-16.1).

| Column type | Charts (SRS 6.5) |
|---|---|
| Integer, Float, Latitude, Longitude | `histogram` (Freedman-Diaconis, at most 50 bins) + `boxplot` |
| Categorical, Boolean | `bar`: top 20 values plus an "Other (N values)" bar |
| Datetime | `timeline`: record counts per day, week or month |
| Text | `length_histogram`: distribution of text lengths |
| Identifier | none |

Every chart is `{id, kind, title, x_label, y_label, data, table}`. `table` (`{columns, rows}`) holds the
same numbers so the interface can offer "view as table" and screen readers can read them (NFR-12).

| `kind` | `data` |
|---|---|
| `histogram` | `bins` [{start, end, count}], `bin_width`, `rule`, `n_values`, `excluded_non_finite`. A bin is [start, end); the last one also contains its end. Bins include empty ones, so the axis is continuous. |
| `boxplot` | `whisker_low`, `q1`, `median`, `q3`, `whisker_high`, `mean`, `outliers`, `outlier_count`, `outliers_truncated`, `n_values` |
| `bar` | `items` [{label, count, pct, is_other}], `total`, `unique_values` |
| `timeline` | `granularity` (`day` / `week` / `month`), `points` [{start, count}] without gaps, `total`, `range_days` |

Mapping to ECharts: `histogram` -> bar series over the bin ranges; `boxplot` -> `boxplot` series
`[whisker_low, q1, median, q3, whisker_high]` plus a scatter for `outliers`; `bar` -> horizontal bar;
`timeline` -> line series.

## Interpretations to confirm with the supervisor

1. **Integer histograms**: the Freedman-Diaconis width is rounded up to a whole number and the bins are
   aligned to integers (width 1 gives exactly one bar per value). Float histograms use the plain rule
   (numpy's `fd`) capped at 50 bins. Small samples can give wide bins: that is the rule itself.
2. **Fallbacks**: if the IQR is zero, Sturges' rule is used (numpy would return a single bin); a single
   repeated value gives one bin of width 1 around it.
3. **Box plot**: whiskers reach the last value within 1.5 x IQR of the box (Tukey). The SRS does not say;
   note that the data-quality outlier warning (F18) uses 3 x IQR. Outliers are limited to 200, spread evenly
   with both extremes kept (no random sample, so the result is reproducible).
4. **Timeline granularity** (the SRS says "chosen by range"): up to 120 days per day, up to 730 days per
   week (weeks start on Monday), beyond that per month. Periods without records are included with count 0.
   Time of day is ignored. All thresholds are in `ProfilingConfig`.
5. **Latitude / Longitude** columns get the numeric charts (the SRS chart table does not list them).
6. Charts use the **valid** values only: missing, invalid and infinite values are left out (the count of
   infinite ones is reported). If the table was sampled (more than 1,000,000 rows) the worker must say so.

Not here: PNG/SVG export, tooltips and zoom (front end), the correlation heatmap (F17) and the data quality
report (F18).

---

# Correlation matrix (`app/profiling/correlation.py`, F17)

Pearson and Spearman matrices of the numeric columns (FR-17.1) and the lists of strong pairs (FR-17.2).
Output: `status` (`ok`, `not_applicable` or `skipped`, with a `reason`), `columns`, `pearson`, `spearman`,
`counts` (rows behind every coefficient, per method), `strong` (`{pearson: [...], spearman: [...]}`, each
pair once, strongest first, `{x, y, r, n}`), `excluded`, `n_rows_used` and `sampled` (per method) and
`tables` (the matrices as rows, for the "view as table" option).

Interpretations to confirm with the supervisor:

1. **Which columns**: Integer and Float only. Booleans, identifiers, latitude / longitude, text and dates are not
   correlated. The 2-to-50 range of the SRS is checked on that count, before constant columns are removed.
2. **Pairwise-complete observations**: missing, invalid and infinite cells are ignored pair by pair. Spearman
   ranks each pair on its own common rows, which is also what `scipy.stats.spearmanr` and
   `DataFrame.corr(method="spearman")` do (verified: they agree with each other and with the tests).
3. **Constant columns** have no correlation: they are left out and listed in `excluded`.
4. **Big tables**: above 500,000 rows a deterministic sample is used. Spearman with missing cells uses at most
   50,000 rows (it ranks every pair separately: 300,000 rows x 40 columns with 5 % missing took 83 s with all
   rows and 21 s this way). Pearson always uses all rows it is given. `n_rows_used` says what was used.
5. **Strong** means |r| >= 0.8 (inclusive), computed separately for each method, so the interface can show the
   list that matches the toggle. One outlier can break Pearson but not Spearman (a test shows 0.81 -> 0.19
   against 0.80 -> 0.79), which is why both are offered.

---

# Data quality report (`app/profiling/quality.py`, F18)

`quality_report` returns `score` (100 minus penalties, never below 0), `warnings`
(`{code, severity, column, position, count, pct, message, details}`), `penalties` (points per code, after the
cap) and a `summary`. The weights table is `ProfilingConfig.quality_weights` (FR-18.2), taken from Appendix C
of the project plan:

| Warning (`code`) | Raised when | Points per warning | Cap |
|---|---|---|---|
| `missing_values` | more than 20 % of a column is null or blank | 4 | 20 |
| `duplicate_rows` | rows repeat an earlier row (table level) | 10 | 10 |
| `constant_column` | two or more values, all equal | 3 | 15 |
| `mixed_types` | more than 5 % of the values do not fit the column's type (see below) | 5 | 15 |
| `outliers` | values beyond 3 x IQR from the quartiles (Integer / Float) | 2 | 10 |
| `high_cardinality` | categorical column with many distinct short values | 1 | 5 |
| `whitespace` | values with leading or trailing spaces | 1 | 5 |
| `possible_id` | a different value in every row, but not an identifier (information only) | 0 | 0 |

The weights are placeholders to calibrate with the instructor's example CSVs. The most a table can lose is 80
points. Interpretations to confirm with the supervisor:

1. **Mixed types** (the SRS gives only the 5 % rule): either a column whose type was chosen by the owner and more
   than 5 % of the values do not fit it, or a text column in which at least half of the values are numbers (or
   dates) but fewer than 95 %, so the type rule did not accept it. Yes/no columns are not checked, postcodes with
   leading zeros are not mixed, and a few stray numbers in a text column are not either. For columns above
   100,000 values the count is an estimate (`details.approximate`).
2. **Outliers** are not checked when the IQR is 0 (most values equal: every other value would be an "outlier") or
   with fewer than 4 values. The box plot of the charts uses 1.5 x IQR for its whiskers; this warning uses 3 x IQR.
3. **Missing** means null or blank. The 20 % limit is strict ("more than").
4. **Whitespace** counts non-blank values whose text changes when trimmed, including numbers that arrive as text
   (` 12`). Blank cells are missing, not whitespace.
5. **Possible ID**: Integer, Text or Categorical columns with a different value in every row, no missing cells and
   at least 5 rows. It is information only and does not change the score.
6. **Constant** needs at least two non-missing values (a single value, or a one-row table, is not "constant").

Not here: showing the warnings (front end) and any rule that needs the original file (encoding problems, rows
that failed to parse).

---

# Permissions (`app/permissions/`)

The single place that decides access to a dataset. Every endpoint that touches a dataset, a version,
a table, a profile or a file calls `authorize`; every list (search, profile pages, API lists) uses
`visible_scope`. Nothing else may decide who sees what.

```python
from app.permissions import Action, Actor, DatasetAccess, Role, Visibility, require, visible_scope

actor = Actor(user_id=user.id, role=Role(user.role), account_type=AccountType(user.account_type),
              suspended=user.suspended, expires_at=user.expires_at, upload_allowed=user.upload_allowed,
              restricted_to_shared=user.restricted_to_shared, via_api_key=request_used_api_key)
dataset = DatasetAccess(owner_id=ds.owner_id, visibility=Visibility(ds.visibility),
                        shared_with=frozenset(share_user_ids), deleted=ds.deleted_at is not None,
                        hidden=ds.hidden, owner_disabled=owner_is_suspended_or_expired)

require(actor, dataset, Action.EDIT)      # raises NotFound (404) / Forbidden (403) / Unauthenticated (401)
decision = authorize(actor, dataset, Action.DOWNLOAD)     # or inspect the Decision yourself
scope = visible_scope(actor)              # for lists: translate it to SQL (see VisibilityScope)
```

| Module | Responsibility |
|---|---|
| `models.py` | enums, `Actor`, `DatasetAccess`, `Decision`, and the three errors with the API error body |
| `policy.py` | `authorize` / `can_view` / `can_download`, `RULES` (who may do what), `visible_scope` for lists |

## Rules (SRS 4.2, FR-2.3, FR-23.5)

* **404 for everything the actor cannot see**, anonymous visitors included, so the existence of a dataset
  is never revealed. The 404 for a private dataset and for a missing one are identical.
* **401 / 403 only on a dataset the actor can see**: 401 if not signed in, 403 if signed in but not
  allowed (for example editing notebook links of someone else's public dataset).
* Instructors have no automatic access to Private datasets: they are domain users, a student must share.
* The visibility matrix (View / Download): Public for everyone; Domain for any active domain user or
  temporary account; Private only for the owner, shared users and admins.

## Interpretations to confirm with the supervisor

1. **What an admin can change** follows the REST API table of the SRS (delete, delete a version, re-run
   profiling, hide/unhide, transfer), not "Full" in the visibility matrix. An admin can *view* everything
   but cannot edit someone else's metadata, shares or notebook links. Change it in `RULES` (one line each).
2. **A temporary account "restricted to shared datasets" (FR-29.3)** keeps Public (anybody can see it
   without signing in) and loses Domain; it still sees whatever is shared with it.
3. **Admin power needs an interactive session**: through an API key an admin is an ordinary user (SRS 11:
   "admin actions require an interactive session").
4. **Hidden by a moderator (F25)**: visible only to the owner and admins, even for users it is shared with.
   **Soft-deleted**: visible only to admins; the owner can only restore it.
5. **Suspended or expired accounts act as an anonymous visitor** (the datasets themselves are not changed).
   An account is valid while `now < expires_at`, so when an admin picks an expiry *date* the F29 code must
   store the end of that day (or midnight after it).
6. **Disabled owner (FR-29.4)**: until the expiry job rewrites the visibility, a dataset of a suspended or
   expired owner behaves as Private (`owner_disabled`), still visible to shared users and admins.
7. **Reporting** needs a signed-in user who can view the dataset.
8. **Lists never include soft-deleted datasets**, not even for admins (they get a trash view).

## What is NOT in this module

Quotas (F26), role changes and the "last admin cannot demote themselves" rule (F03; it also needs a
database lock), validating share targets (only unipu.hr users or active temporary accounts, FR-4.2),
rate limits, and the signed download URL itself. The API layer must also map every resource (version,
table, file, profile) to its dataset before calling `authorize`.

## How it is tested (`tests/permissions/`)

* The 4.2 matrix cell by cell: 8 kinds of actor x 3 visibilities x view / download.
* Every action x every kind of actor on a public dataset, and on a private one they cannot see.
* Hidden, deleted, disabled owner, suspended, expired (with the exact boundary), restricted temporary
  accounts, upload rights, API keys.
* **Equivalence**: `visible_scope` (the list filter) equals `authorize(VIEW)` on all 96 dataset states for
  each of 15 kinds of actor, so the SQL written from the scope cannot drift from the rules.
* General properties: sharing never removes access, hiding or deleting never widens it, only the owner
  writes, an inactive account is never better off than an anonymous visitor.
* A mutation check was run once by hand: nine deliberate bugs (removing the hidden check, 403 instead of
  404, off-by-one expiry, admin power through an API key, ...) were all caught.


---

# Accounts (`app/accounts/`, F03)

Roles (Student, Instructor, Admin), the quota that follows a role, and the rule that the last administrator
cannot be demoted or suspended (FR-3.3).

| Module | Responsibility |
|---|---|
| `roles.py` | pure rules (`plan_role_change`, `plan_suspension`, `initial_role`, quotas) and `RoleService`, which runs them inside a transaction through a `UserStore` |
| `memory.py` | `InMemoryUserStore`, the test double (and a model for the SQL store) |

```python
from app.accounts import RoleService, RoleSettings, parse_admin_emails

service = RoleService(store, RoleSettings(admin_emails=parse_admin_emails(settings.ADMIN_EMAILS)))
plan = service.change_role(actor, target_user_id, "instructor")   # raises LastAdmin, TemporaryAccountRole, ...
plan.new_quota_bytes, plan.over_quota, plan.audit                # the audit entry is already saved
```

**Concurrency.** "How many admins are there" is only true inside the transaction that changes the role. Two
admins demoting each other at the same time can each count "2" and leave nobody. `store.transaction()` must lock
the administrators' rows, for example `SELECT id FROM users WHERE role = 'admin' AND NOT suspended FOR UPDATE`
(or an advisory lock), and `RoleService` reads the count and the acting admin again inside it, so a session that
was demoted a moment ago has no power left. The tests show the problem and the fix: with the lock, 25 rounds of two
admins demoting each other never leave zero admins; with the lock removed (`safe=False`) the same test leaves
zero admins, so the stress test is able to see a missing `FOR UPDATE`.

Interpretations to confirm with the supervisor:

1. **"Last admin" means the last ACTIVE admin.** A suspended admin cannot act, so it does not count. The rule applies
   to any demotion (not only self-demotion) and to suspending the last admin, which would be the same lock-out.
2. **Quota follows the role** (F03: "quota changes accordingly"): it becomes the new role's default only if the
   current quota is the old role's default; a quota an admin set by hand (FR-26.1) is kept. The user's data is never
   deleted: `over_quota` says that a demoted instructor already stores more than the new quota.
3. **Quota values**: Student 500 MB (SRS); Instructor 2 GB (the SRS says only "larger", gap G1); Admin 2 GB (not
   specified). 1 MB = 1,048,576 bytes. Temporary accounts start at 0 (FR-26.1).
4. **Temporary accounts stay Students**, and a suspended account cannot be promoted to Admin.
5. **ADMIN_EMAILS only decides the role when an account is created** (FR-1.4, FR-3.2) and never for temporary
   accounts; an admin's later decision is not undone at the next sign-in.
6. A suspended admin, an expired guest or a deleted user acts as a visitor (401); an admin demoted a moment ago gets 403.

Not here: the SQL `UserStore`, the endpoints, user search, and persisting the audit log (the plan returns the entry).

---

## Handles for the public URL (`app/accounts/handles.py`)

A dataset lives at `/{owner}/{dataset}`. The owner part is a **handle**, never the email address. Pure text rules, no database.

| Function | What it does |
|---|---|
| `slugify(text)` | `Zaposlenici 2026 (konačno)!` becomes `zaposlenici-2026-konacno`; Croatian letters are folded (č ć to c, š to s, ž to z, đ to dj) |
| `is_valid_handle(h)` | 3 to 32 characters of `a-z`, `0-9` and single hyphens, starting and ending with a letter or digit, not a reserved word |
| `handle_from_email(email)` | the first suggestion for a new account: the part before the `@` and before a `+tag` |
| `handle_candidates(base)` | `ana-horvat`, `ana-horvat-2`, ...: endless, every one valid, never a reserved word; the caller takes the first free one |

Interpretations to confirm with the supervisor:

1. **Length 3 to 32** and the character set above (the SRS names the handle but not its rules).
2. **đ becomes `dj`** (`Đurđica` to `djurdjica`), the usual Croatian transliteration; plain `d` is the alternative.
3. **Reserved words** are the routes the application serves (`api`, `healthz`, `readyz`, `docs`, `auth`, `login`, `static`, ...) and
   words that look official (`admin`, `unipu`, `support`, `root`). A test requires every top-level route to be on the list, so a new
   route must be added to it.
4. **Privacy.** Using the part of the address before the `@` as the first suggestion means the public URL shows it. For most people
   that is their name, but it is derived from the email, so the person should be asked to confirm or change it when they first sign in.
5. An address such as `admin@unipu.hr` gets `admin-1`, not `admin`, whatever its role.

Not here: checking that a handle is free (that needs the database and a case-insensitive unique index), the rules for renaming a
handle and redirecting its old URLs, and slug uniqueness per owner.

A bug found while testing it: `handle_candidates` returned the reserved word `user` as its first candidate when the base could not be used
(an empty string, `"!!"`, a 40-letter name) and ignored an uncleaned base such as `Ana Horvat`. Both are fixed and tested, including a
test with random input that requires every candidate to be valid.

---

# Database layer (`app/db/`, ADR 0006)

SQL-first: the schema is plain SQL in `app/db/migrations/`, the queries are plain SQL in the subset PostgreSQL and SQLite share, and
every database test runs on both (SQLite here, PostgreSQL in CI).

| Module | Responsibility |
|---|---|
| `connection.py` | `Database`, transactions, savepoints, the lock, one `IntegrityError`; hides parameter style, datetimes and locking differences |
| `migrate.py` | the migration runner: ordered files, checksums, one lock, `python -m app.db.migrate [--status]` |
| `users.py` | creating users (role from `ADMIN_EMAILS`, quota from the role, handle from the email), quota reservation, and `SqlUserStore` |
| `datasets.py` | creating, sharing, soft delete, `access()` for `authorize`, and the visibility list in SQL |
| `audit.py` | the append-only audit log |
| `../core/valkey.py`, `../core/readiness.py` | `PING` over RESP without a client library; the checks behind `/readyz` (database, pending migrations, queue) |

Applying the schema: `python -m app.db.migrate` (or `AUTO_MIGRATE=true`, which the API honours when it starts; migrations run under a database
lock, so several instances starting together are safe). `/readyz` fails while migrations are pending.

**What the tests prove**

* **The SQL list equals the rules.** `tests/db/test_datasets.py` builds 120 datasets (5 kinds of owner, including a guest whose account
  expires exactly now, x 3 visibilities x hidden x deleted x shared) and 15 kinds of actor, and requires that the SQL listing contains a dataset
  if and only if `scope_allows` says so, and, for datasets that are not deleted, exactly what `can_view` says. Hand-counted numbers (anonymous 4,
  ordinary user 8, with shares 19, admin 60) keep the comparison from being true only because both sides are empty.
* **The last-admin rule holds with real concurrent connections.** Two admins demoting or suspending each other, three at once, in 15 to 20
  rounds each, never leave zero active admins. On PostgreSQL a further test removes the lock and shows that the race then does happen.
* **The quota cannot be overrun.** Twenty uploads of 100 MB at once against 500 MB: exactly five are accepted (`reserve_bytes` is one atomic `UPDATE`).
* **Migrations are safe.** Edited files are refused, a failing migration leaves no trace, four migrators at once apply each version exactly once,
  and the `.sql` files are checked to be inside the built package (a missing `package-data` line would have left them out of the Docker image).

**Design points worth knowing**

* One lock serialises everything that counts or changes administrators: a PostgreSQL advisory lock (not `FOR UPDATE`, which can deadlock when two
  admins change each other), or SQLite's `BEGIN IMMEDIATE`. `SqlUserStore.save` writes only role, suspension and quota, never `used_bytes`, so it cannot
  overwrite bytes an upload has just counted.
* In PostgreSQL a failed statement aborts the whole transaction, so inserts that may lose a race (handle, slug) run inside a savepoint and try the next name.
* `owner_disabled` is derived when a dataset is read, never stored: a dataset becomes private the instant its owner is suspended or a guest's account expires.
* Timestamps are always written by the application, in UTC; SQLite stores them as fixed-width text so that text order is time order.

Interpretations to confirm with the supervisor:

1. **Users** have a handle (3 to 32 characters, unique ignoring case), a unique email (ignoring case) and an optional unique Google `sub`; a guest must have an
   expiry and can only be a Student (checked by the database, not only by the code).
2. **A dataset's URL name** (`slug`) is unique per owner among live datasets; deleting a dataset frees it, and restoring it is refused if the name was reused.
3. **A dataset can be shared with a user, never with the owner**; shares disappear with the dataset.
4. **The audit log has no foreign keys**, so entries outlive the users and datasets they mention.
5. Visibility has **no default**: whoever creates a dataset must choose it.

Not verified here: PostgreSQL itself (the dialect, the advisory lock, savepoints after an error, `psycopg`), which is why `tests/db` is written to run
there in CI; the FastAPI start-up hook that applies migrations; the Valkey ping against a real server (it is tested against a fake one). Not built yet:
a connection pool, the tables for versions, files and profiles (they arrive with the upload endpoint), and the sign-in flow.

---

# Sign-in (`app/auth/`, F01, ADR 0007)

Google sign-in (the only way in, FR-1.1), server-side sessions and the checks around them. Written as plain functions of plain values; the
FastAPI endpoints in `app/api/auth.py` only translate requests into calls to `AuthService`.

| Module | Responsibility |
|---|---|
| `oidc.py` | the Google flow: PKCE, the signed `state`/`nonce` cookie, the URL to Google, Google's keys (cached), and **verification of the ID token's signature** and claims (FR-1.3) |
| `signin.py` | who may sign in: `hd` and the email domain on every sign-in, the active-guest exception, creation on first sign-in with the role from `ADMIN_EMAILS` (FR-1.4, FR-3.2), linking to the Google `sub` |
| `sessions.py` | server-side sessions: only the SHA-256 of the token is stored; 14 days idle, sliding; revoked on sign-out, suspension, guest expiry |
| `cookies.py` | the cookie attributes (HttpOnly, Secure, SameSite=Lax, `__Host-` prefix when secure) and the `Origin` check for requests that change data |
| `service.py` | `AuthService`: `login`, `callback`, `authenticate`, `me`, `logout`, `check_csrf` |
| `../api/deps.py` | `current_user` (401 without a session, 403 for a foreign `Origin` on requests that change data) and `optional_actor` |

**What the tests prove** (`tests/auth`, run with real RSA keys generated by the tests, no network)

* **The signature is really checked.** A token signed by another key, with a known key id but a forged signature, unsigned (`alg: none`), or
  signed with HS256 using Google's public key as the secret (the classic algorithm-confusion attack) is refused; so are wrong audience, issuer,
  `nonce`, expired or future tokens (with a one-minute tolerance), unknown or missing key ids, several audiences without the right `azp`, and any
  email that is not verified. A bug found here: `email_verified: 1` (an integer) was accepted because `1 == True` in Python; only `true` and `"true"` pass now.
* **The domain rule (FR-1.3) is exact.** `hd` and the address's own domain must both be allowed: no personal Gmail, no `ana@unipu.hr.evil.com`, no
  subdomains, and an account that stops belonging to the domain cannot keep signing in. An active guest may sign in with any Google account, an
  expired one is refused at the exact expiry second, and an address already linked to another Google identity is refused.
* **A sign-in cannot be forged or replayed.** A callback with a state the browser never started, a missing or altered cookie, or an attempt older
  than ten minutes is refused before Google is asked anything. A new sign-in revokes the session the browser already had (no session fixation).
  After a sign-in the person is only ever sent to a page on this site (`//evil.com`, `/\t/evil.com` and friends all become `/`).
* **Sessions behave as the SRS says.** Idle for 14 days ends a session at the exact moment, use slides the window, the cookie is renewed when it
  slides, sign-out deletes the row so a kept cookie is useless (FR-1.6), and a suspended user or an expired guest loses the session on the next request.
* **Nothing sensitive leaks.** The database holds no token (only its hash), the logs hold no token, code, cookie, client secret or email address, and
  what the browser may learn about the user (`/me`) has nine fields and no Google identity.

Interpretations to confirm with the supervisor:

1. **Both `hd` and the email's domain must be allowed** (FR-1.3 only names `hd`). They need not be the same domain when several are allowed.
2. **Only inactivity ends a session** (14 days, as FR-1.5 says); there is no absolute maximum lifetime. One is easy to add.
3. **The role comes from `ADMIN_EMAILS` only when the account is created**; a later change by an admin is never undone at sign-in.
4. **A guest is matched by the exact address Google reports.** If the admin types a Gmail address with different dots, the guest is not found and is refused.
5. **The account follows the Google identity (`sub`), not the address:** if the university renames an address the person keeps their account (the stored address is not changed automatically).
6. After a refused sign-in the browser is redirected to `/login?error=<code>` (`domain_not_allowed`, `account_disabled`, `account_conflict`, `email_not_verified`,
   `invalid_state`, `invalid_id_token`, `access_denied`) for the web app to explain; the codes, not the reasons, are shown.

**Getting a Google OAuth client for development** (details of Google's console change, check its current documentation): create an OAuth client of type
"Web application" in a Google Cloud project; add `http://localhost:8080/api/v1/auth/google/callback` as an authorised redirect URI; put the client id and secret in `.env`
(`GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`). To sign in you need a `@unipu.hr` Google account (that is the rule); if the consent screen is "External" in testing mode,
add that account as a test user. For production the university's own client is needed, and its type must be "External" so that guests with personal Google accounts can sign in (decision D8).

Not verified here: the FastAPI endpoints (`tests/api/test_auth_api.py` runs in CI), the real Google endpoints and key URL (constants in `oidc.py`, taken from Google's published
configuration and not checked against it), and the whole thing on PostgreSQL (`tests/db` and `tests/auth` run there in CI). Not built yet: the email-link sign-in for guests without a
Google account (F29, needs email), rate limiting of the sign-in endpoints (FR-24.4), the API keys, and the web login page.

---

# Uploads (`app/uploads/`, F06 and F26, ADR 0008)

Chunked, resumable uploads that end in an immutable dataset version, over a storage interface (ADR 0004).

| Module | Responsibility |
|---|---|
| `service.py` | `UploadService`: `start`, `put_chunk`, `status`, `abort`, `expire`, `finalize` |
| `storage.py` | the `Storage` interface and `FilesystemStorage` (atomic writes, safe keys, nothing created until the first write) |
| `errors.py`, `views.py` | the error codes and the JSON shown to the browser (no storage keys, nothing internal) |
| `../db/uploads.py`, `../db/versions.py` | upload sessions and chunks; versions and files (migration `0004`) |
| `../api/uploads.py` | the five endpoints: `POST /datasets/{id}/uploads`, `GET /uploads/{id}`, `PUT /uploads/{id}/chunks/{n}`, `DELETE /uploads/{id}`, `POST /datasets/{id}/versions` |

**The flow.** `start` declares the file name and size and **reserves that many bytes from the quota at once** (FR-26.2: a file that does not fit is refused before any
byte is sent, with the numbers in the message). The file is then sent in chunks of exactly 8 MiB (the last one is what is left), in any order; sending a chunk again is
harmless; `GET /uploads/{id}` says which chunks arrived, so an interrupted upload resumes (FR-6.7). `finalize` turns one or more finished uploads into the next version.
Cancelling or letting a session expire gives the reserved bytes back.

**What the tests prove** (`tests/uploads`, on SQLite here and PostgreSQL in CI)

* **The quota never drifts.** A test with 120 random starts, chunk sends, cancellations, expiries, finishes and bad files checks after EVERY step that the bytes counted as used equal
  the bytes reserved by live sessions plus the bytes stored in versions. Aborting, expiring and a failed finish refund exactly once.
* **The content decides, not the name (FR-6.8).** A program renamed `.csv` is refused at the first chunk, before the rest is sent, and its quota comes back; one that hides behind a
  text first chunk, JSON saved as `.csv`, and unreadable data are caught when finishing. One bad file cancels only itself; the other files of the request stay open and can be finished.
* **Integrity.** Every chunk can carry a SHA-256 that the server checks; chunks are stored under their hash and never overwritten; the hash of every chunk is verified again when the
  file is put together, so data changed behind our back is detected and nothing half-built is left. A failure while creating the version leaves the uploads open and no orphan files.
* **Concurrency.** Two requests finishing the same upload make exactly one version; five uploads finished at the same moment get version numbers 1 to 5; chunks sent in parallel all arrive.
* **Only the owner.** For anyone else an upload simply does not exist (404); an admin can see a dataset but not add to it; a guest without upload rights, a deleted dataset and an anonymous
  visitor are all refused.
* **Measured (local disk, no network):** a 200 MB CSV in 25 chunks uploaded in 0.6 s and was put together, hashed and checked in 0.8 s with no growth in memory (the assembly is streamed).

Interpretations and limits to confirm with the supervisor (the SRS does not state them):

1. **One mechanism for every size:** FR-6.7 requires chunking above 20 MB; a small file is simply one chunk. The chunk size is 8 MiB (`UPLOAD_CHUNK_MB`, at most 16 because nginx accepts 16 MB bodies; a test ties the two).
2. **An unfinished upload expires after 24 hours** (`UPLOAD_SESSION_HOURS`), at most 10 may be open at once, a version holds at most 20 files, and its note at most 500 characters.
3. **Every version is a full snapshot and all of them count toward the quota** (consistent with the plan's decision on versions); deleting a dataset for good must give those bytes back (not built yet).
4. **Files are stored under opaque ids** (`datasets/<dataset>/<file>`); the original name lives only in the database.
5. **Putting the file together happens in the request that finishes the version.** At the measured speed that is fast, but a slower store may call for doing it in the worker.
6. **The dataset keeps the order "most recently changed first":** a new version updates the dataset's change time.

Not verified here: the HTTP endpoints (`tests/api/test_uploads_api.py` runs in CI), PostgreSQL (`tests/uploads` runs there in CI), and behaviour with a real network between browser and server. Not built yet: the endpoints to
create and edit a dataset's metadata (needed to use these over HTTP; the repository exists), the cleanup job that calls `expire` on a schedule, the profiling worker that picks up versions with `profile_status = 'pending'`, signed download
URLs (FR-2.5), and purging a deleted dataset's files.

---

# File loader (`app/ingest/`, F06 and SRS 6.1)

`load_file(path, filename, encoding=None, delimiter=None)` checks a file by its content, detects its encoding and
delimiter, reads it in chunks and returns one `LoadedTable` per table (one per Excel sheet), each with
`total_rows` and `sampled`. `profile_file(...)` also profiles every table and records in the profile whether it is a
sample (`table["sampled"]`, `table["original_row_count"]`). Every refusal is a `LoadError` with a `code` and a
message written for the person who uploaded the file (HTTP 422).

| Module | Responsibility |
|---|---|
| `sniff.py` | content checks (magic bytes, zip bombs), encoding, delimiter |
| `readers.py` | CSV / TSV, JSON (streaming), JSON Lines, XLSX, XLS |
| `sampling.py` | uniform reservoir sampling |
| `loader.py`, `pipeline.py` | `load_file`, `profile_file` |

**What is checked (FR-6.8).** The content must match the extension. A renamed program, image, PDF, archive,
database, Word or PowerPoint file is refused with what it looks like ("'data.csv' is a Windows program (.exe or
.dll), not a dataset file"); an Excel file called `.csv` (or the other way round) is a mismatch; JSON saved as `.csv`
is a mismatch. `.json` and `.jsonl` can be swapped (a warning is added). Text that merely starts like a signature
(a CSV whose first column is called `MZ`) is not refused. `.xlsx` files that expand beyond 2 GB or hold more than
10,000 internal files are refused without extracting them.

**Encoding (FR-6.5).** UTF-8 (checked over the whole file, not just the start), UTF-8 with BOM, UTF-16 (with or
without BOM) and Latin-1, plus **Windows-1250**, which is what Croatian Windows exports use (an extension of the SRS).
The reason for the choice is returned so the interface can show it, and the user can override both encoding and
delimiter; a wrong override is an error, not mojibake.

**Delimiter.** Comma, semicolon, tab or pipe, chosen by which one splits the sampled rows into the same number of
fields (quotes respected), so a semicolon file with decimal commas is read correctly.

**CSV and TSV** are read as text so nothing is converted before type detection (leading zeros survive, `NA` stays a
value). The fast pandas reader is used in the normal case. If anything is irregular, an exact reader built on the
`csv` module takes over: rows with more fields than the header are skipped and reported with their line number
("2 rows with more fields than the header were skipped (first one at line 4: ...)"), and a header with fewer names
than the rows gets `Unnamed: n` columns instead of silently losing data. (`skip_bad_lines=False` makes bad rows an error.)

**JSON** must be an array of objects (SRS). It is parsed as a stream, so a large file is never held in memory;
an object that is not an array, an item that is not an object, or a syntax error is reported with the item number.
Nested objects become `a.b` columns and lists are kept as compact JSON text. JSON Lines is read the same way.

**Excel.** Each sheet is a separate table (FR-6.6); leading and trailing blank rows and trailing blank columns are
dropped, blank rows between data are kept; hidden sheets are flagged. Formula cells give their saved value, so a
workbook written by a library that never calculated them shows empty cells.

**Sampling (SRS 6.1).** Above `max_rows` (1,000,000) rows the table is a uniform random sample of that size: every
row gets a random key and the rows with the smallest keys are kept, so the sample is uniform, reproducible (seeded),
independent of the chunk size, returned in the original row order, and costs about one chunk of memory.

Measured here (1 CPU): a 108 MB CSV with 2.5 million rows loads and is sampled to 1 million in 4.3 s (+233 MB of
memory); upload to full profile of that file takes 16.3 s (peak 707 MB); 1.2 million JSON Lines records load in
5.4 s; the exact reader for damaged CSV costs about three times the fast one (2.5 s against 0.8 s per million rows).

Limits and things not done:

* **`.xls` (old Excel) needs `xlrd` and is NOT TESTED**: it was not installed in the development environment, so only
  the detection and the "xlrd missing" message are covered. Test it with real files before relying on it.
* CSV files without a header row are not supported: the first row is always the header.
* On a sampled table, rules that look at the whole column (a 1, 2, 3, ... counter, uniqueness) see only the sample.
* Parquet, SQLite and ZIP (F09, Could) are not read; `.xlsm` and password-protected workbooks are refused with a message.
* Only the first sheet row is taken as the header, and merged cells keep their value only in the top-left cell.


---

# API skeleton (`app/main.py`, `app/core/`)

| Module | Responsibility |
|---|---|
| `core/settings.py` | every setting from environment variables, validated at start-up, with the production rules; secrets masked in `repr` and `redacted()` |
| `core/logging.py` | one JSON object per line, request id, masks secrets, hides sign-in link tokens in paths |
| `core/errors.py` | error bodies in the SRS format (`{"error": {"code", "message"}}`), 429 with `Retry-After`, 500 without details |
| `core/health.py` | readiness checks in parallel with timeouts; failure details never leave the server |
| `main.py` | `create_app()`: request id and access log middleware, the error handlers, `/healthz` (liveness), `/readyz` (readiness), `/api/v1/meta`, docs at `/api/docs` |

Run it without Docker:

```
export SESSION_SECRET=$(python -c "import secrets; print(secrets.token_urlsafe(48))")
export DATABASE_URL=postgresql+psycopg://unipu:pw@localhost:5432/unipu VALKEY_URL=redis://localhost:6379/0
uvicorn app.main:create_app --factory --reload
```

**What was and was not run.** Settings, logging, error bodies, health checks and the repository consistency checks have
tests that were run. `main.py` could not be run where it was written (FastAPI was not installed), so `tests/api` skip
themselves there; run them with `pip install -e ".[api,dev]" && pytest tests/api`, and expect the first run to find a detail
or two.

Decisions to confirm:

1. `/healthz` is liveness only (it never calls the database, so an outage does not make the orchestrator restart the
   API); `/readyz` is readiness and returns 503 when a registered check fails. The SRS names only `/healthz` (NFR-15).
2. A 404 for an unknown route and the 404 for a hidden dataset have the same body, so neither reveals anything.
3. Unexpected errors return a 500 with a request id and nothing else; the traceback goes to the log with the same id.
4. The access log records method, path (without query string, sign-in link token hidden), status and duration.
5. Responses under `/api/v1` carry `Cache-Control: no-store`.
6. nginx overwrites `X-Forwarded-For` with the address it sees, so a client cannot choose the address used for rate
   limits (FR-24.4). If the university puts another proxy in front, that line must change (see the comment in `nginx.conf`).
7. The storage backend is the filesystem until decision D1 is made (`docs/adr/0004-object-storage.md`).
