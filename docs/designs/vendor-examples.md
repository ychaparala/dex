# Commands from vendor examples, phrasings by hand

Status: draft, revised after the design review (`review_log.md`, "Review of vendor-examples"). Needs the
maintainer's approval before any code or data changes, and the maintainer to confirm the licensing points marked
"confirm".

## Problem

Every template is written by hand from a CLI's docs. That keeps quality high but coverage slow, and the commands
users ask for most are often the ones vendors already list as examples. #48 started on this: 12 aws templates from
the AWS CLI's own examples, and `snapshot` saves argo's cobra `Examples:` sections. Other sources with a license that
allows reuse:

| Source | License | dex tools covered (pages or files) |
| --- | --- | --- |
| AWS CLI `awscli/examples` | Apache-2.0 | aws-core, aws-data, aws-emr, aws-s3 (5,937 example files, 12 used) |
| tldr-pages | CC BY 4.0 | aws 350, docker 316, kubectl 227, az 196, terraform 122, gcloud 92, duckdb 8, and others |
| kubectl and helm `--help` examples | Apache-2.0 | kubectl, helm |
| DuckDB docs | MIT | duckdb |

NL2Bash (GPL-3.0) and NL2SH-ALFA (labelled MIT, but built from sources with mixed terms) stay out: the model ships
under Apache-2.0, and their licenses or provenance don't fit.

## What the user sees

More requests get a correct command for the tools they already use. The prompt, context lines and output format are
unchanged. No side effect on the user's machine.

## Product rules touched

None directly: the prompt, context lines and output format are unchanged, and the model is retrained on more
templates as with any data PR. Licensing is the constraint: every template keeps its source and license under
`sources:`, and the `dex-model` wheel's `NOTICE` must attribute the CC BY material the data uses.

## Proposal

1. **Fix the attribution gap that exists today.** `kubectl.yaml` (kubernetes/website), `azure.yaml` (Microsoft
   Learn), `gcloud.yaml` (CC BY 4.0) and `jq.yaml` (CC BY 3.0) already cite CC BY sources, but
   `training/package/NOTICE` names none of them, and the table in `training/README.md` lists kubectl and gcloud as
   Apache-2.0. Add one fixed CC BY block to `NOTICE` (source, authors, license link, "adapted") covering each CC BY
   source the data cites, tldr-pages included once it is used, and correct the README table. `package_model.py`
   copies `NOTICE` as is, so no code changes. Confirm: whether command syntax alone triggers attribution, and
   whether the AWS CLI's own `NOTICE` (Apache-2.0 §4(d)) has to be carried, since #48 used its examples.
2. **Reuse the snapshot pipeline for cobra CLIs.** kubectl and helm are cobra CLIs under Apache-2.0, so adding them
   to `EXAMPLE_LICENSES` (and `COBRA_TOOLS` where missing) makes `snapshot` save their `Examples:` sections, as it
   does for argo. No new parser.
3. **Write the next batches by hand, core tools first.** Turn saved and AWS CLI examples into templates as
   `TOOL_SPEC.md` already says: keep the command syntax, write the intents in your own words, list the source and
   license. Start with the `priority: core` tools (aws, dbt, duckdb, airflow, spark, kafka, snowsql), where tldr has
   little, then kubectl and helm from the snapshots. No phrasing is written by a language model. tldr's descriptions
   are not used as intents: `TOOL_SPEC.md` asks for the author's own words, and they would need attribution and a
   change notice (CC BY 4.0 §3(a)).
4. **Keep source text out of git.** Notes used while writing templates (example lists, tldr descriptions) stay
   outside the repository; committed files hold commands, links and hand-written intents only. New intents are
   checked against the held-out slice's requests like any other, by `merge`.
5. **A tldr candidate lister later, only if needed.** If the hand-written batches show that finding uncovered
   commands is the bottleneck, add `nl2sh.py examples <tool>` reading a local tldr checkout and listing commands no
   template covers, in its own note.

## Alternatives

1. **Import examples with their descriptions** (description as intent, example as body). Fastest, but the intents
   are someone else's text, one phrasing per command, written for a reader of the page rather than as a request, and
   against `TOOL_SPEC.md`'s own-words rule.
2. **A new `examples` command for every source now** (this note's first draft). More code before knowing whether
   finding candidates is the slow part; kubectl and helm don't need it.
3. **Attribution fix, existing snapshot pipeline, hand-written core batches (proposed).** Fixes what already ships
   without attribution, reuses code, and points the work at dex's data-engineering users.

## Risk

Hand-writing stays the bottleneck, so coverage grows gradually. tldr targets general use, not data engineering, so
it may add little for the core tools.

## Files that change after approval

`training/package/NOTICE` (the CC BY block), `training/README.md` (the license table), `training/nl2sh.py`
(`EXAMPLE_LICENSES`, `COBRA_TOOLS`), `training/TOOL_SPEC.md`, snapshots for kubectl and helm, and later data PRs with
new templates.
