# Release 3766795 models on the runtime-aligned eval

The existing 0.5B Q4_K_M and Q8_0 GGUFs ran on the Jetson Orin Nano with the same
[server, predictor and scorer](release-3766795.md#commands) used for the original release.
Both GGUF digests match the original run. No model weights changed. The eval went from 246 to
228 rows and four retained rows received revised context. The two columns for each model
measure performance on different eval sets.

New eval SHA-256 `cddc7a44e7ef832c4faec626f6079a31991c81130182e7f773517dc6a63d80ee`.
Predictions, request logs, score reports, parser checks, and server logs are in
`/home/omnigent/dex-runs/rescore-context-gaps/` on the Jetson.

| Metric | Q4_K_M old | Q4_K_M new | Q8_0 old | Q8_0 new |
| --- | ---: | ---: | ---: | ---: |
| Exact match | 94/246 (38.2%) | 86/228 (37.7%) | 102/246 (41.5%) | 94/228 (41.2%) |
| Normalized match | 94/246 (38.2%) | 86/228 (37.7%) | 102/246 (41.5%) | 94/228 (41.2%) |
| Command head match | 165/246 (67.1%) | 152/228 (66.7%) | 169/246 (68.7%) | 156/228 (68.4%) |
| dex parser pass | 243/246 (98.8%) | 225/228 (98.7%) | 245/246 (99.6%) | 227/228 (99.6%) |
| Bash parser pass (placeholders filled) | 243/246 (98.8%) | 225/228 (98.7%) | 246/246 (100.0%) | 228/228 (100.0%) |
| Bash parser pass (raw) | 213/246 (86.6%) | 195/228 (85.5%) | 214/246 (87.0%) | 196/228 (86.0%) |
| dbt/DuckDB native parser pass | 18/26 (69.2%) | 16/23 (69.6%) | 18/26 (69.2%) | 16/23 (69.6%) |

The dex parser treats token-limit truncation as a failure. The native check uses dbt Click and
DuckDB SQL for the tagged references. New dbt prompts carry no version hint, so the check uses
dbt 1.12.7. DuckDB uses 2.0.1 and skips predictions without inline SQL.

## Per-tool normalized accuracy

Exact and normalized match counts coincide for all tools in both runs.

| Tool | Q4_K_M old | Q4_K_M new | Q8_0 old | Q8_0 new |
| --- | ---: | ---: | ---: | ---: |
| airbyte | 0/2 (0.0%) | 0/2 (0.0%) | 0/2 (0.0%) | 0/2 (0.0%) |
| airflow | 8/20 (40.0%) | 8/19 (42.1%) | 7/20 (35.0%) | 7/19 (36.8%) |
| argo | 2/3 (66.7%) | 2/3 (66.7%) | 2/3 (66.7%) | 2/3 (66.7%) |
| astro | 4/8 (50.0%) | 4/8 (50.0%) | 4/8 (50.0%) | 4/8 (50.0%) |
| aws-core | 3/9 (33.3%) | 3/9 (33.3%) | 4/9 (44.4%) | 4/9 (44.4%) |
| aws-data | 6/11 (54.5%) | 6/11 (54.5%) | 8/11 (72.7%) | 8/11 (72.7%) |
| aws-emr | 8/18 (44.4%) | 5/14 (35.7%) | 8/18 (44.4%) | 5/14 (35.7%) |
| aws-s3 | 7/11 (63.6%) | 4/8 (50.0%) | 10/11 (90.9%) | 7/8 (87.5%) |
| azure | 2/2 (100.0%) | 2/2 (100.0%) | 2/2 (100.0%) | 2/2 (100.0%) |
| clickhouse | 1/2 (50.0%) | 1/2 (50.0%) | 1/2 (50.0%) | 1/2 (50.0%) |
| confluent | 4/11 (36.4%) | 4/11 (36.4%) | 5/11 (45.5%) | 5/11 (45.5%) |
| csvkit | 0/2 (0.0%) | 0/2 (0.0%) | 0/2 (0.0%) | 0/2 (0.0%) |
| curl | 1/11 (9.1%) | 1/11 (9.1%) | 1/11 (9.1%) | 1/11 (9.1%) |
| dagster | 0/2 (0.0%) | 0/2 (0.0%) | 0/2 (0.0%) | 0/2 (0.0%) |
| databricks | 6/16 (37.5%) | 6/15 (40.0%) | 6/16 (37.5%) | 6/15 (40.0%) |
| dbt | 8/14 (57.1%) | 8/13 (61.5%) | 8/14 (57.1%) | 8/13 (61.5%) |
| dlt | 1/2 (50.0%) | 1/2 (50.0%) | 1/2 (50.0%) | 1/2 (50.0%) |
| docker | 0/2 (0.0%) | 0/2 (0.0%) | 0/2 (0.0%) | 0/2 (0.0%) |
| duckdb | 2/14 (14.3%) | 2/12 (16.7%) | 3/14 (21.4%) | 3/12 (25.0%) |
| flink | 2/3 (66.7%) | 1/2 (50.0%) | 2/3 (66.7%) | 1/2 (50.0%) |
| gcloud | 5/5 (100.0%) | 5/5 (100.0%) | 5/5 (100.0%) | 5/5 (100.0%) |
| helm | 0/2 (0.0%) | 0/2 (0.0%) | 0/2 (0.0%) | 0/2 (0.0%) |
| jq | 0/3 (0.0%) | 0/3 (0.0%) | 0/3 (0.0%) | 0/3 (0.0%) |
| kafka | 8/13 (61.5%) | 8/13 (61.5%) | 8/13 (61.5%) | 8/13 (61.5%) |
| kcat | 0/3 (0.0%) | 0/3 (0.0%) | 0/3 (0.0%) | 0/3 (0.0%) |
| kubectl | 1/4 (25.0%) | 1/4 (25.0%) | 1/4 (25.0%) | 1/4 (25.0%) |
| meltano | 0/2 (0.0%) | 0/2 (0.0%) | 0/2 (0.0%) | 0/2 (0.0%) |
| mysql | 0/2 (0.0%) | 0/2 (0.0%) | 0/2 (0.0%) | 0/2 (0.0%) |
| prefect | 1/2 (50.0%) | 1/2 (50.0%) | 1/2 (50.0%) | 1/2 (50.0%) |
| psql | 0/2 (0.0%) | 0/2 (0.0%) | 1/2 (50.0%) | 1/2 (50.0%) |
| rclone | 0/2 (0.0%) | 0/2 (0.0%) | 0/2 (0.0%) | 0/2 (0.0%) |
| rpk | 0/2 (0.0%) | 0/2 (0.0%) | 0/2 (0.0%) | 0/2 (0.0%) |
| snowflake-cli | 5/9 (55.6%) | 5/9 (55.6%) | 5/9 (55.6%) | 5/9 (55.6%) |
| snowsql | 1/5 (20.0%) | 1/4 (25.0%) | 1/5 (20.0%) | 1/4 (25.0%) |
| spark | 5/19 (26.3%) | 4/16 (25.0%) | 5/19 (26.3%) | 4/16 (25.0%) |
| sqlite3 | 1/2 (50.0%) | 1/2 (50.0%) | 1/2 (50.0%) | 1/2 (50.0%) |
| terraform | 1/2 (50.0%) | 1/2 (50.0%) | 1/2 (50.0%) | 1/2 (50.0%) |
| trino | 1/2 (50.0%) | 1/2 (50.0%) | 1/2 (50.0%) | 1/2 (50.0%) |
| yq | 0/2 (0.0%) | 0/1 (0.0%) | 0/2 (0.0%) | 0/1 (0.0%) |

## Dropped or merged eval rows

Numbers are one-based line numbers in `77f8329:training/data/eval.jsonl`.

| Row | Template | Request | Reason |
|---:|---|---|---|
| 16 | `airflow.webserver.af2` | bring up the ui on airflow 2 | duplicate of eval row 15 |
| 61 | `aws-emr.cluster.ssh` | emr ssh | target needs hidden values: CLUSTER_ID, KEY_FILE |
| 63 | `aws-emr.cluster.create-logs-idle` | emr cluster with logging and auto-termination policy | target needs hidden values: BUCKET |
| 69 | `aws-emr.cluster.terminate` | tear down the cluster, I'm done with it | target needs hidden values: CLUSTER_ID |
| 71 | `aws-emr.cluster.state` | check if the cluster is ready | target needs hidden values: CLUSTER_ID |
| 74 | `aws-s3.cp.upload` | aws s3 cp file to bucket | target needs hidden values: BUCKET |
| 77 | `aws-s3.mb` | set up a fresh bucket | target needs hidden values: BUCKET |
| 81 | `aws-s3.sync.upload` | aws s3 sync local to bucket | target needs hidden values: BUCKET |
| 122 | `databricks.clusters.running` | find clusters in RUNNING state | duplicate of eval row 121 |
| 136 | `dbt.run.both` | dbt run plus on both sides | duplicate of eval row 135 |
| 154 | `duckdb.distinct` | number of unique ids | target needs hidden values: FILE |
| 158 | `duckdb.out.column` | noheader list mode output | target needs hidden values: FILE |
| 163 | `flink.run.detached` | deploy a streaming job jar in the background | target needs hidden values: JAR |
| 219 | `snowsql.get` | copy from internal stage to local | target needs hidden values: CONN |
| 221 | `spark.submit.files` | make a file available in every executor's working dir | target needs hidden values: CONF_FILE, APP_PY |
| 224 | `spark.submit.kafka` | include spark-sql-kafka-0-10 for spark 4.3.0 | target needs hidden values: APP_PY |
| 233 | `spark.conf.memory_overhead` | more off-heap headroom for pyspark executors | target needs hidden values: APP_PY |
| 246 | `yq.merge` | yq eval-all merge | target needs hidden values: FILE |
