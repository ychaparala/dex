# Held-out eval slice

No model or prediction changed. This adds `data/eval-heldout.jsonl` (133 rows) and removes its commands from
train. `data/eval.jsonl` is byte-identical (SHA-256 `e1a52cc1890c98917444e3be2e49b0bfde4e528583f7ec932281e0d7567889b3`).

## Overlap with train

Overlap counts eval rows whose reference command, after `score`'s `normalize`, equals some train answer.

| Slice | Before (train 5,733) | After (train 5,420) |
| --- | ---: | ---: |
| Seen (`eval.jsonl`, 228) | 212 / 228 | 211 / 228 |
| Held-out (`eval-heldout.jsonl`, 133) | 133 / 133 (all were train rows) | 0 / 133 |

The one seen reference that left train is `CLUSTER_ID=j-2AXK7Q1ZB3TQ9 && aws emr list-steps --cluster-id
"$CLUSTER_ID"`: its only train rows shared an intent with a held-out pin.

## How the rows were chosen

A one-off script read the committed parts and pins and wrote `data/eval-heldout-pins.jsonl`. The pins file is the
source of truth; `merge` validates it like `eval-pins.jsonl`. The script considered the rows `merge` would put in
train, in part order, and kept a row only when:

- its validation is `ok` or `ok-some-versions` (of the 133 references, 62 passed a real CLI parser, 12 the
  spark-submit help comparison or a jq filter compile, and 59 `bash -n` only, as recorded on each row);
- at least one value differs from the template's default, so the request or context names it and the model can
  copy it;
- its normalized command differs from every seen reference and alternate, and no other template instance in the
  parts produces it;
- holding it out removes at most 4 train rows and leaves at least 3 rows of its template in train;
- no other held-out row uses its template.

Quotas were proportional to each tool's train rows, 130 rows in total, at least 2 per tool. Candidates were taken in
a fixed shuffled order (`stable_rng("heldout", tool)`). airbyte has 1 row because only one of its rows met the
conditions. The slice has 66 plain, 50 resampled and 17 context rows; 10 are destructive.

## How much train shrank

313 rows left train: the 133 held-out rows and 180 rows that share an intent, request or template instance with
one. No template lost all its train rows (1,125 templates in train before and after).

| Tool | Held-out rows | Train before | Train after | Rows removed | Templates removed |
|---|---|---|---|---|---|
| airbyte | 1 | 48 | 46 | 2 | 0 |
| airflow | 8 | 331 | 319 | 12 | 0 |
| argo | 2 | 105 | 103 | 2 | 0 |
| astro | 4 | 165 | 157 | 8 | 0 |
| aws-core | 4 | 184 | 172 | 12 | 0 |
| aws-data | 5 | 222 | 204 | 18 | 0 |
| aws-emr | 7 | 311 | 295 | 16 | 0 |
| aws-s3 | 4 | 186 | 174 | 12 | 0 |
| azure | 2 | 106 | 101 | 5 | 0 |
| clickhouse | 2 | 59 | 54 | 5 | 0 |
| confluent | 5 | 233 | 220 | 13 | 0 |
| csvkit | 2 | 97 | 93 | 4 | 0 |
| curl | 6 | 243 | 231 | 12 | 0 |
| dagster | 2 | 82 | 77 | 5 | 0 |
| databricks | 6 | 276 | 262 | 14 | 0 |
| dbt | 6 | 258 | 242 | 16 | 0 |
| dlt | 2 | 69 | 65 | 4 | 0 |
| docker | 2 | 89 | 83 | 6 | 0 |
| duckdb | 6 | 269 | 253 | 16 | 0 |
| flink | 2 | 91 | 86 | 5 | 0 |
| gcloud | 5 | 224 | 217 | 7 | 0 |
| helm | 2 | 72 | 67 | 5 | 0 |
| jq | 3 | 130 | 123 | 7 | 0 |
| kafka | 6 | 276 | 267 | 9 | 0 |
| kcat | 2 | 109 | 105 | 4 | 0 |
| kubectl | 4 | 161 | 156 | 5 | 0 |
| meltano | 2 | 74 | 72 | 2 | 0 |
| mysql | 2 | 67 | 59 | 8 | 0 |
| prefect | 2 | 94 | 90 | 4 | 0 |
| psql | 2 | 104 | 101 | 3 | 0 |
| rclone | 2 | 59 | 51 | 8 | 0 |
| rpk | 2 | 101 | 97 | 4 | 0 |
| snowflake-cli | 4 | 186 | 171 | 15 | 0 |
| snowsql | 2 | 104 | 96 | 8 | 0 |
| spark | 7 | 295 | 275 | 20 | 0 |
| sqlite3 | 2 | 70 | 66 | 4 | 0 |
| terraform | 2 | 77 | 72 | 5 | 0 |
| trino | 2 | 41 | 39 | 2 | 0 |
| yq | 2 | 65 | 59 | 6 | 0 |
| total | 133 | 5733 | 5420 | 313 | 0 |
