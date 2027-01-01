# Product requirements

The pages below say who Local Data Platform is for, what it should do and what could be built on it. They were pages of the docs site until 0.1.8. The docs now describe the platform as it is, so these pages were moved here, outside the site, exactly as they were at 0.1.8. The path of each page is its path under `docs/wiki/` at that release, and `git show v0.1.8:docs/wiki/PATH` prints the original.

They say what the platform was meant to be, and they are not documentation of what it does today. Each row says what a page asks for and what became of it, checked against the code of 0.1.8. A status of Built means that the package does what the page asks. Partly built means that it does some of it, and Built differently means that the feature exists in another shape. Not built means that nothing in the package does it, and Reference only is for a page that asks for nothing.

| Page | What it asks for | Status | At 0.1.8 |
|---|---|---|---|
| [PROBLEM_STATEMENT.md](PROBLEM_STATEMENT.md) | A local data platform that saves the cost of cloud infrastructure and development time and can scale up to the cloud. A table names a business as its user, and the text below it names individuals with personal data. | Partly built | The default setup runs on a laptop with no server and no cloud account. A config can name a `rest` or `glue` catalog and `s3://` paths. Profiles and a cloud runner are planned for 0.2.0. |
| [PROJECT_OVERVIEW.md](PROJECT_OVERVIEW.md) | A Python library to build, test and run a whole data platform on one machine, from ingestion to reporting, and to scale up to the cloud later. | Partly built | Milestones 0.1.1 to 0.1.8 are released, and the package now covers ingestion, warehousing, scheduling, gold tables, monitoring, reporting, data science insights and questions in plain English. The scale up to the cloud is as for the problem statement. |
| [VISION.md](VISION.md) | Personal data mastery with Python, private by default, on a laptop. The page lists what works, which is an offline default setup, data that stays in your folders and registries for new sources, targets and catalog types. It lists as planned engines for Pandas, Dask or Polars and shared templates for common personal data problems. | Partly built | All three features that the page lists as working are in the package. There is no engine for Pandas, Dask or Polars, because `SupportedEngine` lists PyArrow, PySpark, DuckDB and BigQuery. The package has built-in insight templates for churn, retention, sessions and funnels, which are for business questions and are not the shared templates for personal data problems that the page plans. |
| [TECHNICAL_SPECIFICATIONS.md](TECHNICAL_SPECIFICATIONS.md) | One link, to an article about Apache PyIceberg. | Reference only | The package depends on PyIceberg, and the tables it writes are Apache Iceberg tables. |
| [PRODUCT_DEVELOPMENT.md](PRODUCT_DEVELOPMENT.md) | A utility that pulls GitHub issues and pull requests, with a `github.Repo` that represents the repository, a `github.Item` that is an issue or a pull request, and a method that fetches all items. | Built differently | `local_data_platform.github` has an `Item` class and the functions `get_items` and `get_item`. It has no `Repo` class. |
| [GITHUB.md](GITHUB.md) | The prompt for a coding assistant that was to write the same utility, with `Repo`, `Item` and `Item.fetch_all_items`, and an example script. | Built differently | A note at the top says what was built instead, which is the module above. It names two scripts that use the module, and `scripts/fetch_closed_items.py` is not in the repository after 0.1.8. The prompt builds on `scripts/github_api.py`, which was gone by 0.1.8 too. |
| [business/PROPOSAL.md](business/PROPOSAL.md) | A page that offers solutions built on the platform to businesses in tourism, retail, food and more. They are an agentic marketing analyser, photo management and sharing, and fraud detection, which is marked as coming soon. | Not built | The page says that none of it is a product or a feature of the library. No file of `src`, `examples`, `tests`, `spark`, `tools` or `scripts` mentions photos, EXIF data, fraud, tour operators or a marketing analyser. |
| [business/MARKETING_DATA_ANALYSIS.md](business/MARKETING_DATA_ANALYSIS.md) | An AI agent that gives marketing advice by location to small and mid-sized tour and activity operators, from their social media, online travel agency, review and campaign data. Its rollout has six phases that add up to 23 weeks, under a heading that says six months. It names a team of 10 and gives a cloud and infrastructure cost estimate in rupees. | Not built | The page says that none of it is a product or a feature of the library, and the search that is described for the proposal finds nothing. |
| [usecases/PHOTO_MANAGEMENT.md](usecases/PHOTO_MANAGEMENT.md) | A way to compress, tag and share personal photos from a laptop without uploading the collection to a third-party service, as a use case that the platform could grow into. | Not built | The page says that the platform has no photo features, and that is still true. |
| [workflow/PHOTO_MANAGEMENT.md](workflow/PHOTO_MANAGEMENT.md) | A code sketch of the photo use case. | Not built | The sketch imports `storage_base`, `in_memory_storage`, `photo_processing` and `local_server`, and none of them is in the package. The page says that it is a concept and not working code. |

## The requirements that were built

[examples/restaurant/PRD.md](../examples/restaurant/PRD.md) is the requirements document of a restaurant data mart, and it stays with its example. It has a table that says which requirements each milestone from 0.1.2 to 0.1.7 delivers, and the example runs one layer for each of those milestones.

## Where they started

- [Issue 29](https://github.com/tusharchou/local-data-platform/issues/29), Align on Product Framework, was opened on 3 October 2024. It states a product mission for small businesses and says which product the library was being tested with.
- [A comment of 22 November 2024](https://github.com/tusharchou/local-data-platform/issues/5#issuecomment-2493516553) on issue 5 calls itself the example PRD for the MVP. It is not copied here.

## Reading the pages today

The pages are as they were, so some things in them are out of date or do not work from this folder.

- The docs have since replaced the wording of the mission that three of these pages use, which is a toy box for data in `PROJECT_OVERVIEW.md` and personal data mastery in `PROBLEM_STATEMENT.md` and `VISION.md`. The docs now state one mission, in [docs/about.md](../docs/about.md), and where that page differs from these three it is the current one.
- The Quickstart link at the end of `VISION.md` pointed at `docs/quickstart.md` and does not resolve from here. Its link to `PROBLEM_STATEMENT.md` does.
- The five links in `business/PROPOSAL.md` that are only `#` point at the top of the page.
- Five pages carry a note written for the docs site, which starts with `!!!` and shows as plain text on GitHub. They are `GITHUB.md`, `business/PROPOSAL.md`, `business/MARKETING_DATA_ANALYSIS.md`, `usecases/PHOTO_MANAGEMENT.md` and `workflow/PHOTO_MANAGEMENT.md`.
- Seven of the pages were changed on 12 October 2026 (commit `e122ddc`), mainly to add notes that say what is a proposal and what is not built. The other three, `PROJECT_OVERVIEW.md`, `TECHNICAL_SPECIFICATIONS.md` and `PRODUCT_DEVELOPMENT.md`, are as they were when they came into the repository on 27 July 2025 (commit `09755aa`).

## Keeping the index true

Each page needs a row in the table, and each row that opens with a link needs a page. `tests/test_prd_folder.py` fails when they disagree, when a row has a status that is not one of the five described above (the test has its own list of them), or when a Markdown link on this page points at a file that is not there. It does not read the pages themselves.
