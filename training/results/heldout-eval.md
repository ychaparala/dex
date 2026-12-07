# Held-out eval slice

No model or prediction changed. This adds `data/eval-heldout.jsonl` (128 rows, 37 of the 39 tools) and removes its
commands from train. `data/eval.jsonl` is byte-identical (SHA-256
`e1a52cc1890c98917444e3be2e49b0bfde4e528583f7ec932281e0d7567889b3`).

## Acceptance criteria for a held-out row

1. **Answerable.** Every variable value in the reference is named in the request, shown in the context lines, a
   `<placeholder>`, or the literal `default` for a connection or profile the context doesn't name (AWS or
   Databricks profile, Snowflake connection). A Kubernetes namespace counts only when the request or context
   names it. The command adds
   no consequential choice the request didn't ask for: no row limits, pagers, `--yes`, overwrite, deploy mode, auth
   mode, invented query, payload, field list, branch or mount path. Every row was read by hand against this rule.
2. **Valid.** The pin matches a current part row whose validation is `ok` or `ok-some-versions` (`check_eval_pins`).
3. **Unseen at scorer level.** No train answer equals the reference after `normalize`, and no train answer is a
   SEMANTIC match (`score_answer`) for the reference and its request. `merge` enforces both (`check_no_leak`).
4. **Not reworded in train.** `merge` drops every train row of the same tool whose request shares at least half of
   the distinct words in the two requests together with a held-out request (word-set Jaccard >= 0.5). For example,
   dbt's train request `dbt run` is dropped against the held-out `dbt run on ci` (2 shared words of 4), so a
   near-duplicate phrasing can't stand in for the held-out request.
   The filter compares requests within one tool only. 28 cross-tool pairs reach 0.5 across 16 held-out requests.
   One example is a Kafka train row that names the same topic and consumer group as a Confluent held-out request.
   Such a row can hint at the intent and values, but the held-out command stays unseen. A blanket cross-tool
   cutoff would also drop unrelated operations that share a resource name, such as viewing the Spark UI and
   stopping a Spark job, so it is left out. Word overlap can also drop a distinct same-tool intent, such as
   `dbt run just int_order_items` against the held-out `dbt test just int_order_items`.

## Data built from the old phrasings

These numbers come from the committed parts, which predate #29's new phrasings: main merged #29 without
regenerating `data/`. The rebuild needs every pinned tool environment (`setup-envs`) plus the aws, jq and duckdb
validators, which the machine that made this PR doesn't have. A `build --refill` there passed the pin check but grew
only the bash-checked tools and recorded no version checks, so it wasn't kept. `build_part` now restores the rows of
both pin files, so a full `build` on a machine with the environments keeps every held-out pin, and `merge` then
applies criteria 2 to 4. That rebuild, and this file's numbers after it, are left for a follow-up.

## Overlap with train

Exact: some train answer equals the reference after `normalize`. Semantic: some train answer is a SEMANTIC match
for the reference and its request (exact matches included).

| Slice | Train on main (5,733), exact | semantic | Train after (5,400), exact | semantic |
| --- | ---: | ---: | ---: | ---: |
| Seen (`eval.jsonl`, 228) | 212 | 214 | 211 | 213 |
| Held-out (`eval-heldout.jsonl`, 128) | 128 (all were train rows) | 128 | **0** | **0** |

The one seen reference that left train is `CLUSTER_ID=j-2AXK7Q1ZB3TQ9 && aws emr list-steps --cluster-id
"$CLUSTER_ID"`: its only train rows shared an intent with a held-out pin.

## Train delta

Removals only: 333 lines of `train.jsonl` on main are gone and none were added (compared as multisets of raw JSONL
lines). They are the 128 held-out rows, 168 rows that share an intent, request text or template instance with one,
and 37 near-duplicate requests (criterion 4). The share of context rows is unchanged at 8.7% (500 of 5,733 on main,
472 of 5,400 after). `merge` deduplicates prompts before it drops held-out rows, so a dropped row keeps its dedup slot and no
duplicate prompt from a later part row takes its place in train. No template lost all its train rows.

## How the rows were chosen

A one-off script read the committed parts and pins and wrote `data/eval-heldout-pins.jsonl`. The pins file is the
source of truth, and `merge` validates it like `eval-pins.jsonl`. The script considered the rows `merge` would put in
train, in part order. It kept a row only when it met criteria 1 to 3 above, and when:

- at least one value comes from the request or context;
- its normalized command differs from every seen reference and alternate;
- holding it out removes at most 4 train rows and leaves at least 3 rows of its template in train;
- no other held-out row uses its template.

Quotas were proportional to each tool's train rows, 130 in total, at least 2 per tool. Candidates were taken in a
fixed shuffled order (`stable_rng("heldout", tool)`), and templates rejected in the manual review were excluded
before rerunning. The result has 61 plain, 53 resampled and 14 context rows; 9 are destructive.

Tools short of their quota:

- trino and mysql have no rows. Every template defaults to a concrete server or user (`https://trino.example.com`,
  `MYSQL_HOST=localhost MYSQL_USER=root`) that no request names. Answerable rows for them need template changes,
  which would rebuild their parts.
- airbyte and clickhouse have 1 row each, because only one row met the criteria.

## Validation evidence

Of the 128 references, 61 passed a real CLI parser (aws-parse, airflow-argparse, dbt-click, snow-click,
duckdb-sql-parse, and the Cobra help parsers of databricks, confluent, astro, argo and rpk). Another 8 passed only
the spark-submit help comparison or a jq filter compile. 59 passed only `bash -n`.

These tools' references have no live-parser evidence at all: airbyte, azure, clickhouse, csvkit, dagster, dlt,
docker, flink, gcloud, helm, jq, kafka, kcat, kubectl, meltano, prefect, psql, rclone, snowsql, sqlite3 and yq
(`bash -n` only), plus curl and terraform (`bash -n` and jq compile) and spark (`bash -n` and the help comparison).
One databricks and one snowflake-cli row are `bash -n` only too.

## Per tool

| Tool | Held-out rows | Validators | Train on main | Train after | Rows removed | Of which near-duplicate | Templates removed |
|---|---:|---|---:|---:|---:|---:|---:|
| airbyte | 1 | bash 1 | 48 | 46 | 2 | 0 | 0 |
| airflow | 8 | airflow-argparse 8 | 331 | 318 | 13 | 2 | 0 |
| argo | 2 | argo-help-parse 2 | 105 | 101 | 4 | 2 | 0 |
| astro | 4 | astro-help-parse 4 | 165 | 157 | 8 | 0 | 0 |
| aws-core | 4 | aws-parse 4 | 184 | 172 | 12 | 1 | 0 |
| aws-data | 5 | aws-parse 5 | 222 | 202 | 20 | 2 | 0 |
| aws-emr | 7 | aws-parse 7 | 311 | 289 | 22 | 5 | 0 |
| aws-s3 | 4 | aws-parse 4 | 186 | 171 | 15 | 2 | 0 |
| azure | 2 | bash 2 | 106 | 104 | 2 | 0 | 0 |
| clickhouse | 1 | bash 1 | 59 | 58 | 1 | 0 | 0 |
| confluent | 5 | confluent-help-parse 5 | 233 | 219 | 14 | 1 | 0 |
| csvkit | 2 | bash 2 | 97 | 91 | 6 | 2 | 0 |
| curl | 6 | bash 4, jq-compile 2 | 243 | 231 | 12 | 0 | 0 |
| dagster | 2 | bash 2 | 82 | 77 | 5 | 0 | 0 |
| databricks | 6 | bash 1, databricks-help-parse 5 | 276 | 261 | 15 | 1 | 0 |
| dbt | 6 | dbt-click 6 | 258 | 237 | 21 | 5 | 0 |
| dlt | 2 | bash 2 | 69 | 65 | 4 | 0 | 0 |
| docker | 2 | bash 2 | 89 | 83 | 6 | 0 | 0 |
| duckdb | 6 | duckdb-sql-parse 6 | 269 | 248 | 21 | 3 | 0 |
| flink | 2 | bash 2 | 91 | 86 | 5 | 0 | 0 |
| gcloud | 5 | bash 5 | 224 | 215 | 9 | 1 | 0 |
| helm | 2 | bash 2 | 72 | 67 | 5 | 1 | 0 |
| jq | 3 | bash 3 | 130 | 125 | 5 | 0 | 0 |
| kafka | 6 | bash 6 | 276 | 263 | 13 | 2 | 0 |
| kcat | 2 | bash 2 | 109 | 107 | 2 | 0 | 0 |
| kubectl | 4 | bash 4 | 161 | 155 | 6 | 0 | 0 |
| meltano | 2 | bash 2 | 74 | 72 | 2 | 0 | 0 |
| mysql | 0 | - | 67 | 67 | 0 | 0 | 0 |
| prefect | 2 | bash 2 | 94 | 90 | 4 | 0 | 0 |
| psql | 2 | bash 2 | 104 | 98 | 6 | 0 | 0 |
| rclone | 2 | bash 2 | 59 | 51 | 8 | 0 | 0 |
| rpk | 2 | rpk-help-parse 2 | 101 | 92 | 9 | 5 | 0 |
| snowflake-cli | 4 | bash 1, snow-click 3 | 186 | 172 | 14 | 1 | 0 |
| snowsql | 2 | bash 2 | 104 | 99 | 5 | 0 | 0 |
| spark | 7 | bash 2, spark-submit-opts 5 | 295 | 275 | 20 | 1 | 0 |
| sqlite3 | 2 | bash 2 | 70 | 64 | 6 | 0 | 0 |
| terraform | 2 | bash 1, jq-compile 1 | 77 | 72 | 5 | 0 | 0 |
| trino | 0 | - | 41 | 41 | 0 | 0 | 0 |
| yq | 2 | bash 2 | 65 | 59 | 6 | 0 | 0 |
| total | 128 |  | 5733 | 5400 | 333 | 37 | 0 |

## Rows changed after review

Row numbers are one-based lines of `eval-heldout-pins.jsonl` in each version.

### Second review (be25d9d → this version)

Rows 83 (`helm.rollback`), 98 (`kubectl.port_forward.spark_ui`) and 99 (`kubectl.spark.delete_app`) used
`NAMESPACE=default` that neither the request nor the context named. The `default` exception now covers only
connections and profiles. The three rows were replaced by `helm.uninstall` (`helm uninstall in data`),
`kubectl.port_forward.spark_ui` with the namespace from the context (`Kubernetes namespace is data`), and
`kubectl.get.pods` (`list pods in namespace airflow`). `kubectl.secret.from_literal`, which the rerun also offered,
was excluded because it invents a username and a password variable. The audit then found no unstated value in any
held-out row, and every namespace value (argo, helm and kubectl rows) is named in the request or context.

### First review (c5f2f3b → be25d9d), as of this version

The first version had 133 rows. Compared with it, 56 were removed for the reasons below and 51 added; the other 77
are unchanged.

| v1 row | Template | Request | Why it was removed |
|---:|---|---|---|
| 3 | airflow.variables.set | update variable s3_bucket | states no source for `VALUE=prod` |
| 5 | airflow.backfill.dry_run | what would a backfill from 2024-10-01 to 2025-02-28 do | states no source for `DAG_ID=daily_sales_etl` |
| 6 | airflow.pools.set | create pool default_pool with 4 slots | states no source for `DESCRIPTION=limit warehouse load` |
| 7 | airflow.backfill.create.reprocess | backfill hourly_events_load and also rerun failed runs | states no source for `FROM_DATE=2025-01-01`, `TO_DATE=2025-01-31`, `MAX_RUNS=3` |
| 9 | airflow.dags.trigger.logical_date | run the dag as of 2025-01-15 | states no source for `DAG_ID=daily_sales_etl` |
| 10 | argo.logs.follow | follow logs of backfill-orders-9fz3m | states no source for `NAMESPACE=argo` |
| 11 | argo.submit.from_cron | trigger cron workflow weekly-report now | states no source for `NAMESPACE=argo` |
| 15 | astro.deployment.logs | show scheduler logs of deployment cm0abc123def456ghi789 | `--error` contradicts the requested scheduler logs |
| 16 | aws-core.logs.filter-events | search log group /ecs/etl-worker for Exception | unrequested `--max-items 50` truncates results |
| 29 | aws-emr.steps.add-command-runner-spark | submit spark-submit through command-runner.jar on j-3UN6WX5RRO2AG | states no source for `SCRIPT=s3://<bucket>/jobs/etl.py`, `STEP_NAME=spark-submit` |
| 31 | aws-emr.steps.add-spark-profile | run s3://analytics-code/spark/dedupe.py on emr with my data-prod credentials | states no source for `REGION=us-east-1` |
| 34 | aws-s3.cp.cat | print the first lines of s3://raw-events-prod/exports/orders.csv | unrequested `head -n 20` |
| 35 | aws-s3.sync.dryrun | dry run a sync of ./dist to s3 to see what would change | states no source for `PREFIX=output/` |
| 36 | azure.blob.upload | put a local file into blob storage | states no source for `BLOB=data.csv` |
| 39 | clickhouse.insert.csv | insert a csv with header into clickhouse | states no source for `CH_HOST=localhost`, `TABLE=events` |
| 46 | csvkit.sql_query | group a csv by a column with sql | states no source for `COLUMN=status` |
| 47 | curl.schema_registry.latest | get the latest schema for subject customers-key | states no source for `SR_URL=http://localhost:8081` |
| 48 | curl.confluent.produce | write one event to page_views using curl | invents the event payload |
| 49 | curl.http.upload_multipart | send a file with a form post | states no source for `URL=https://api.example.com/v1/upload` |
| 50 | curl.spark_history.apps | list the last 50 completed spark applications from the history server | states no source for `SHS_URL=http://localhost:18080` |
| 55 | databricks.jobs.list_runs | recent run history for job 987654321012 | states no source for `LIMIT=10` |
| 59 | databricks.fs.upload | put a csv into dbfs | states no source for `REMOTE_PATH=dbfs:/Volumes/main/raw/landing/` |
| 69 | docker.compose.logs | tail the kafka service logs in the stack | unrequested `--tail 100` |
| 70 | docker.cp.from_container | copy /opt/airflow/logs out of container pg | states no source for `DEST=.` |
| 72 | duckdb.hive | read hive partitioned parquet under data/sales | unrequested `limit 10` |
| 74 | duckdb.convert.partitioned | write events.parquet as parquet partitioned by country into partitioned | unrequested `overwrite_or_ignore` |
| 76 | duckdb.attach.postgres | attach postgres database app on 10.0.0.5 | states no source for `TABLE=public.orders` |
| 79 | gcloud.dataproc.submit_spark_jar | run a scala spark job on the adhoc-spark dataproc cluster | states no source for `CLASS=com.example.Main`, `JAR=gs://<bucket>/jars/app.jar`, `REGION=us-central1` |
| 81 | gcloud.bq.extract | bq extract to gs://analytics-exports/orders/part-*.csv.gz | states no source for `TABLE=dataset.table` |
| 83 | gcloud.dataproc.submit_pyspark | submit gs://acme-artifacts/jobs/daily_sales.py as a pyspark job to dataproc cluster etl-cluster | states no source for `REGION=us-central1` |
| 84 | helm.get_values | helm get values | states no source for `RELEASE=airflow` |
| 85 | helm.show_values | helm show values into airflow-defaults.yaml | states no source for `CHART=apache-airflow/airflow` |
| 86 | jq.to_csv | convert the json array in users.json to csv | states no source for `OUT_FILE=out.csv` |
| 87 | jq.select_gt | ids of records where amount is greater than 3600 | states no source for `FILE=data.json` |
| 88 | jq.array_to_ndjson | json array to ndjson / jsonl | states no source for `OUT_FILE=out.ndjson` |
| 90 | kafka.groups.reset_earliest | reset consumer group billing-service to earliest on clickstream.v1 | states no source for `BOOTSTRAP=localhost:9092` |
| 91 | kafka.topics.describe | how many partitions does payments have | states no source for `BOOTSTRAP=localhost:9092` |
| 93 | kafka.offsets.latest | get the latest offsets of payments | states no source for `BOOTSTRAP=localhost:9092` |
| 94 | kafka.consume.sasl | consume clickstream.v1 from a sasl_ssl cluster using config/client-ssl.properties | states no source for `BOOTSTRAP=localhost:9092` |
| 95 | kcat.consume.json_jq | consume clickstream.v1 as json envelopes and pull out the payload | states no source for `BOOTSTRAP=localhost:9092` |
| 96 | kcat.produce.echo | send one message ping to user-events with kcat | states no source for `BOOTSTRAP=localhost:9092` |
| 99 | kubectl.port_forward.spark_ui | forward the spark ui of driver pod daily-sales-driver to localhost 4040 | states no source for `NAMESPACE=default` |
| 100 | kubectl.spark.delete_app | delete spark application spark-pi | states no source for `NAMESPACE=default` |
| 102 | meltano.run.env | use the dev environment for this sync | states no source for `TAP=tap-github`, `TARGET=target-postgres` |
| 103 | mysql.file | execute a .sql file with mysql | states no source for `MYSQL_HOST=localhost`, `MYSQL_USER=root` |
| 104 | mysql.dump | dump database analytics to backup.sql | states no source for `MYSQL_HOST=localhost`, `MYSQL_USER=root` |
| 107 | psql.copy.in | load users.csv into sales.invoices with \copy | states no source for `PG_URI=postgresql://<user>@<host>:5432/<db>` |
| 108 | psql.dump.custom | dump the database to backup.dump in custom format | states no source for `PG_URI=postgresql://<user>@<host>:5432/<db>` |
| 114 | snowflake-cli.git.list_files | snow git list-files | invents the branch `main` |
| 117 | snowsql.file | apply ddl/create_tables.sql to snowflake | train answer `CONN=dev` scores as a SEMANTIC match (H1); also `CONN=default` unstated |
| 118 | snowsql.export.tsv.noheader | snowsql quiet tsv output for scripting | states no source for `QUERY=select table_name from analytics.information_schema.tables` |
| 119 | spark.k8s.submit_ns | spark on k8s with namespace and driver service account | states no source for `K8S_API=k8s://https://k8s-api.example.com:6443`, `IMAGE=apache/spark:4.0.1`, `APP=local:///opt/spark/work-dir/app.py` |
| 123 | spark.submit.venv_archive | run etl/load_events.py on yarn with a packed virtualenv conda_env.tar.gz | unrequested `--deploy-mode cluster` |
| 126 | sqlite3.export.json | get rows from orders as json | states no source for `DB=app.db` |
| 130 | trino.file | run sql file reports/daily.sql on trino | states no source for `SERVER=https://trino.example.com` |
| 131 | trino.execute.csv | export select * from hive.raw.events where dt = '2025-06-01' from trino to orders.csv as csv with header | states no source for `SERVER=https://trino.example.com` |

| v2 row | Template | Request |
|---:|---|---|
| 5 | airflow.dags.trigger | kick off a run of hourly_events_load now |
| 6 | airflow.dags.show | save a graph image of hourly_events_load to dag.dot |
| 7 | airflow.dags.delete | wipe dag customer_dim_refresh from airflow without prompting |
| 8 | airflow.dags.pause.regex | turn off all hourly dags at once |
| 9 | airflow.dags.trigger.conf | trigger hourly_events_load with config {"env": "staging"} |
| 10 | argo.lint | lint workflow wf/hello-world.yaml |
| 11 | argo.template.list | show workflowtemplates in default |
| 15 | astro.deployment.inspect | inspect deployment clx1a2b3c4d5e6f7g8h9 |
| 19 | aws-core.lambda.update-code | deploy dist/handler.zip to lambda notify-slack |
| 30 | aws-emr.steps.state | check status of step s-1NV9KQ0TT7W2E |
| 31 | aws-emr.cluster.master-ip | private ip of the master node on j-3UN6WX5RRO2AG |
| 34 | aws-s3.cp.download | download s3://analytics-lake/exports/orders_2025-06.csv to the current directory |
| 35 | aws-s3.api.head-object | show metadata for s3 object exports/orders.csv in analytics-lake |
| 37 | azure.auth.login_sp | authenticate a service principal in tenant 00000000-0000-0000-0000-000000000000 |
| 45 | csvkit.json | turn a csv into pretty json |
| 48 | curl.databricks.run_now | start job 123456789 in the workspace via api |
| 49 | curl.http.download_remote_name | download https://data.example.com/dumps/events.parquet keeping its original file name |
| 50 | curl.http.timing | how long does a request to https://example.com/ take |
| 51 | curl.databricks.runs_get | check the state of databricks run 112233445566 |
| 58 | databricks.fs.upload.dir | recursively upload folder ./fixtures to dbfs:/Volumes/main/bronze/files/ overwriting |
| 59 | databricks.secrets.put.file | store the contents of id_rsa as secret ssh-key |
| 68 | docker.build | build an image tagged spark-app:dev from this directory |
| 69 | docker.exec.shell | open a shell in container kafka |
| 73 | duckdb.describe | describe a parquet file |
| 74 | duckdb.count | duckdb count star on a file |
| 75 | duckdb.glob.count | count rows across all files matching exports/**/*.parquet |
| 80 | gcloud.storage.cp_upload | upload events.parquet to gs://acme-raw/uploads/ |
| 81 | gcloud.gsutil.cp_parallel | gsutil -m cp -r ./output to gs://etl-staging/batch/ |
| 82 | gcloud.dataproc.clusters_list | list dataproc clusters in europe-west1 |
| 83 | helm.repo.add | add the apache-airflow helm repo from https://charts.bitnami.com/bitnami |
| 84 | helm.uninstall | helm uninstall in data |
| 85 | jq.select_eq | keep only objects in orders.json where status is RUNNING |
| 86 | jq.length | count records in a json file |
| 87 | jq.pretty | pretty print config.json |
| 90 | kafka.topics.list_sasl | list topics on a secured cluster using sasl_ssl.properties |
| 91 | kafka.topics.list | list kafka topics on localhost:29092 |
| 92 | kafka.topics.under_replicated | check for under replicated partitions on localhost:29092 |
| 93 | kafka.quorum.status | show kraft metadata quorum status on localhost:29092 |
| 94 | kcat.docker.metadata | run kcat from docker to list brokers on broker1.example.com:9092 |
| 95 | kcat.metadata | list brokers and topics on broker1.example.com:9092 with kcat |
| 98 | kubectl.port_forward.spark_ui | view spark ui for a job running on kubernetes |
| 99 | kubectl.get.pods | list pods in namespace airflow |
| 101 | meltano.config.list | list settings for tap-postgres |
| 104 | psql.connect.flags | connect to warehouse on 10.0.0.12 as app |
| 105 | psql.connect.uri | open psql on postgresql://etl@db.example.com:5432/analytics |
| 113 | snowflake-cli.git.fetch | fetch latest commits for git repository dbt_project_repo |
| 114 | snowsql.variable | run load.sql with variable tablename set to customers |
| 115 | snowsql.query | run select current_role() with snowsql |
| 121 | spark.install.tarball | download and extract the spark 4.1.1 binary release |
| 122 | spark.yarn.client | submit jobs/daily_orders.py to yarn in client mode |
| 124 | sqlite3.open | inspect a .db file |
