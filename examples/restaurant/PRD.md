# Restaurant Data Mart - Product Requirements Document (PRD)

## Objective
To build a data mart for managing restaurant data, enabling seamless data collection, storage in Iceberg, and reporting to Slack through the LDP (Lakehouse Data Platform).

---

## Key Features

### 1. Data Collection
- **Source**: Collect data from restaurant management systems, APIs, and manual uploads.
- **Data Types**:
  - Restaurant details (name, location, cuisine, etc.)
  - Menu items and pricing
  - Sales and revenue data
  - Customer reviews and ratings
- **Validation**: Ensure data integrity with schema validation and deduplication.

### 2. Data Storage
- **Storage Format**: Apache Iceberg for efficient querying and versioning.
- **Partitioning**: Partition data by restaurant ID and date for optimized performance.
- **Metadata Management**: Maintain metadata for schema evolution and auditing.

### 3. Reporting and Notifications
- **Slack Integration**:
  - Send daily/weekly reports on key metrics (e.g., revenue, top-performing restaurants).
  - Alert on anomalies (e.g., sudden drop in sales).
- **Dashboards**: Provide visual insights into restaurant performance using BI tools.

### 4. Automation via LDP
- **ETL Pipelines**:
  - Extract data from sources.
  - Transform data into a unified schema.
  - Load data into Iceberg tables.
- **Scheduling**: Automate pipelines using LDP's orchestration capabilities.
- **Monitoring**: Track pipeline health and data quality metrics.

---

## Technical Requirements

### 1. Data Schema
- **Restaurant Table**:
  - `restaurant_id` (string, primary key)
  - `name` (string)
  - `location` (string)
  - `cuisine` (string)
  - `created_at` (timestamp)
- **Sales Table**:
  - `sale_id` (string, primary key)
  - `restaurant_id` (string, foreign key)
  - `amount` (decimal)
  - `sale_date` (date)
  - `created_at` (timestamp)

### 2. The tables of the example

`examples/restaurant` builds this data mart on a laptop, from synthetic data that a seeded generator writes. The two
tables above become the six that a restaurant system would export. The sales table is `orders` and `order_lines`.

| Table | Key | Columns |
|---|---|---|
| `restaurants` | `restaurant_id` | `name`, `location`, `cuisine`, `created_at`, `description` |
| `menu_items` | `menu_item_id` | `restaurant_id`, `name`, `category`, `price`, `description` |
| `customers` | `customer_id` | `name`, `city`, `signed_up_at` |
| `orders` | `order_id` | `restaurant_id`, `customer_id`, `order_ts`, `channel` (`dine_in`, `takeaway` or `delivery`), `total_amount`, `updated_at` |
| `order_lines` | `order_id`, `line_no` | `menu_item_id`, `quantity`, `unit_price` |
| `reviews` | `review_id` | `order_id`, `customer_id`, `restaurant_id`, `rating`, `comment`, `reviewed_at` |

Orders arrive in dated batches that every milestone reuses. Batch 1 covers January to June 2026. Batch 2 covers July
2026 and five late orders from the end of June, which were placed on time and only synced in July. After that comes
one drop file a day, from 1 to 7 August 2026. `updated_at` is when the restaurant system last changed an order, and
the models use it to tell the versions of an order apart.

**The data mart.** Four gold tables sit on these six. `gold_daily_sales` has the orders, the revenue and the average ticket
of each restaurant on each day it had an order. `gold_menu_item_weekly` has what each menu item sold in each week.
`gold_restaurant_scorecard` has, for each restaurant, the orders and the revenue of the last 30 days, the rating from all
its reviews and its rank in its city. `churn_by_month` has the churn and the active customers of each month. Each has an
owner, a grain, a description of every column and a gate of checks that run before it is written.

**Churn.** A customer churns in the month they stop ordering. For month M, `customers_at_start` is the number of
customers with an order in month M minus 1, `churned` is the number of those customers with no order in month M, and
`churn_rate` is `churned` divided by `customers_at_start`, or null when `customers_at_start` is 0. The first month has
no row. The gold layer and the insights of later milestones use this definition.

### 3. What each milestone delivers

The example grows by one layer for each milestone of the [roadmap](../../docs/roadmap.md), and `run.py --layer NAME` runs
one layer. This table says which feature of the requirements above each milestone delivers.

| Milestone | Layer | What it delivers | Requirements it covers |
|---|---|---|---|
| 0.1.2 Warehousing | `warehouse` | The exports load into raw Iceberg tables, dbt models are tested and published as versioned tables, and churn is counted by month, with late orders and time travel | Data collection, data storage |
| 0.1.3 Orchestration | `orchestration` | The nightly drops run as a workflow, with windows, a backfill that stops at a bad row and resumes, retries and a scheduler | Scheduling |
| 0.1.4 Self Serving Gold Layer | `gold` | The data mart (#97). The gold tables have an owner, a meaning and a gate, they publish together as a release, and the metrics are defined once. A faulty batch is stopped before it is written, and the tables reach people as an Excel file, a DuckDB file and a catalog page. The scheduled refresh is the `gold` task of `workflows/daily_orders.json` | Validation, metadata management, key metrics |
| 0.1.5 Monitoring | `monitoring` | The orders table carries an SLA, and `ldp monitor` checks it between runs. A late table, a short batch, a new column and a day of low revenue each raise an alert, a fresh night resolves them, and `ldp status` shows every pipeline on one screen | Anomaly alerts, pipeline health |
| 0.1.6 Business Intelligence Reporting Dashboarding | `bi` | Delivered. A daily report and a weekly review on the gold tables, whose tiles name the metrics. They are built into a site that opens with no network, with a data health panel on every page. The daily report goes to Slack once for each day, a second send is skipped, and the gold tables reach BI tools as one DuckDB file. The live dashboard shows the same reports | Slack reports, dashboards |
| 0.1.7 Data Science Insights | `insights` | The orders and the events of the app become six insights, which are churn, cohort retention, a churn training set, sessions, a funnel and reply rates, and each is a gold table with a contract and checks. The training set has a split that never moves, and it is pinned and exported as a CSV file | Dashboards, user behaviour |

The anomaly alerts and the Slack reports are issues of their own, in 0.1.5 and 0.1.6, and they link #97. The events of the
app and the insights over them are #89, in 0.1.7.

### 4. Iceberg Configuration
- Enable time travel and schema evolution.
- Optimize for large-scale queries.

### 5. Slack Integration
- Use Slack Webhooks for notifications.
- Configure channels for different types of reports.

---

## Success Metrics
- Reduced manual effort in managing restaurant data.
- Improved data accuracy and reporting timeliness.
- Increased adoption of insights by stakeholders.

---

## Timeline
- **Week 1-2**: Requirements gathering and schema design.
- **Week 3-4**: Build ETL pipelines and Iceberg integration.
- **Week 5**: Implement Slack reporting and dashboards.
- **Week 6**: Testing and deployment.

---

## Stakeholders
- **Product Owner**: [Your Name]
- **Engineering Team**: Data Engineers, Backend Developers
- **Business Team**: Restaurant Managers, Analysts