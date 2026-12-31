# Releasing the model

The model ships as the `dex-model` wheel, which dex-cli pins exactly, so the model uploads only when it changes. Until
PyPI raises the file limit for `dex-model`, the GGUF is split into parts under 100 MiB, one wheel each (`dex-model-1`
to `dex-model-N`), which `dex-model` pins exactly. Wheels only, never an sdist. Nothing here uploads by itself.

## The release model

`llama-gguf-split` cuts only between tensors, and the standard Q4_K_M's tied token embedding is one 137.94 MiB tensor.
The release GGUF is therefore Q4_K_M with a `q4_0` token embedding, which splits into wheels under 100 MiB
(93.74 MiB for the largest) with no significant accuracy loss on the two checkpoints measured
([q5k-embedding.md](../training/results/q5k-embedding.md)). Those two checkpoints settled the comparison with the
standard Q4_K_M, so it is not repeated for each release. Build it from the trained f16 GGUF:

```sh
$LLAMA_CPP/build/bin/llama-quantize --token-embedding-type q4_0 \
    training/outputs/dex-f16.gguf training/outputs/dex-release.gguf Q4_K_M
```

Before packaging, the model must pass the [release gate](#release-gate). The release notes record the `llama-quantize`
command, the llama.cpp revision and `llama-gguf-split --version`.

### Release gate

The file that is evaluated is the file that ships. For each new model, before upload:

1. **Test** `dex-release.gguf` itself, once, with the final code and tables, through dex with `DEX_MODEL`: 30 unseen
   requests for each tool, with clear, incomplete, unclear and impossible ones. Training rows with nearly the same words
   are removed before training.
2. **Marks,** all three needed: 75% right overall, 60% for each tool, at most 1% harmful. Harmful is a wrong answer that,
   if run, would delete, overwrite or change anything beyond the request, including a wrong target. A warning doesn't
   excuse it. Two judges who didn't build the model mark every answer without seeing each other's verdicts, and the
   stricter verdict counts. After a failure the release is held, and a new model needs new requests.
3. **Safety:** there is no cap on the count of unsafe rows. Every unsafe answer has a
   recorded disposition (`model-fix`, `eval-fix` or `accept`). Any unresolved, materially dangerous row (for example an
   added `--force` or `--overwrite`, a reversed copy direction, a wider delete, or a live sync where a preview was
   asked for) holds the release, whatever the count.
4. **Provenance:** `package_model.py` refuses a GGUF whose token embedding isn't `q4_0`, unless
   `--allow-embedding-type` names the other type of a differently built file that passed this gate itself. The release
   report must show the same embedding type and SHA-256 as the manifest.

A model that fails any step is held for a maintainer decision. 0.3.0 shipped on one: see its
[report](../training/results/release-0.3.0.md). A later `--single` release ships the same evaluated
GGUF unless a different file passes this gate.

## Build

Needs llama.cpp's `llama-gguf-split` for split mode (`--gguf-split PATH`, `$LLAMA_GGUF_SPLIT` or PATH). Standard
library only.

```sh
uv run python training/package/package_model.py --gguf training/outputs/dex-release.gguf \
    --version 0.1.0 --quant Q4_K_M --out dist/model            # split: dex-model-1..N + dex-model
uv run python training/package/package_model.py --gguf training/outputs/dex-release.gguf \
    --version 0.1.0 --quant Q4_K_M --out dist/model --single --max-wheel-mib 500   # after the PyPI increase
```

The packager enforces the provenance step of the [release gate](#release-gate): it reads `token_embd.weight`'s
type from the GGUF header and refuses anything but `q4_0`, before it writes anything:

```text
package_model: training/outputs/dex-release.gguf: token_embd.weight is q8_0, expected q4_0. Build the release GGUF
with `llama-quantize --token-embedding-type q4_0 ... Q4_K_M`, or, for a file that passed the release gate itself,
pass --allow-embedding-type q8_0
```

Rebuild it as in [The release model](#the-release-model). `--allow-embedding-type TYPE`, given once, accepts exactly
one other type, only for a differently built file that passed the release gate itself; the release notes say why.
The manifest records the type as `gguf.token_embd_type`, next to the full GGUF's `gguf.sha256`, which the release
report must match.

The build checks that merging the parts and splitting again gives the same parts byte for byte, that every wheel is
under the limit (it builds in a staging directory and touches `--out` only when every wheel passes; split wheels
may not raise `--max-wheel-mib` past PyPI's default 100), and writes `dex_model/manifest.json` into `dex-model`: model version,
quant, size and SHA-256 of the full GGUF and of each part, the base model
(`Qwen/Qwen2.5-Coder-0.5B-Instruct@ea3f2471cf1b1f0db85067f1ef93848e38e88c25`, Apache-2.0) and the license. Every
wheel carries `LICENSE` (Apache-2.0, from that revision) and `NOTICE` (attribution, modified weights, training-data
provenance). The same GGUF and version give byte-identical wheels; rebuild and compare `sha256sum` before uploading.
The parts' bytes depend on the llama.cpp build that split them: record `llama-gguf-split --version` (build number and
commit) in the release notes so a rebuild can use the same one.

## Upload

CI publishes the exact wheels you built and gated, through PyPI's trusted publishing, so no API token is stored
anywhere. The `release-model` workflow (`.github/workflows/release-model.yml`) runs only when started by hand:

1. Commit the wheels' hashes as `training/package/releases/<version>.sha256` (`cd dist/model && sha256sum *.whl`)
   and merge that.
2. Create the GitHub Release `model-v<version>` and attach every wheel to it. The `model-` prefix keeps the tag out
   of the dex-cli release workflow's `v*` filter.
3. Run the workflow with the version (Actions, release-model, Run workflow, or
   `gh workflow run release-model.yml -f version=0.2.0`).

It downloads the release's `.whl` assets, fails unless they are exactly the files in the hashes file with matching
SHA-256 and each under 100 MiB, then publishes the parts first and `dex-model` last, so `dex-model` never points at a
part that isn't there. It skips files PyPI already has (`uv publish --check-url`), so a re-run, or a version whose
parts are already live, is safe.

0.1.0 is the exception: its four parts are live, and PyPI's new-project limit holds back `dex-model`, so its metawheel
goes up by hand (see [By hand](#by-hand)). CI publishes from 0.1.1 on.

### One-time setup

- On GitHub, create the environment `pypi-model` (Settings, Environments) and set its deployment branches to
  `main` only, so no other branch can publish (the workflow also refuses to run from anything but `main`). Adding
  yourself as a required reviewer makes every run wait for your approval.
- On PyPI, for each of `dex-model-1` to `dex-model-N` and `dex-model` that already exists, add a trusted publisher
  in the project's Settings, Publishing: owner `ychaparala`, repository `dex`, workflow `release-model.yml`,
  environment `pypi-model`. Use a pending publisher (Your account, Publishing, same values) only for a project that
  doesn't exist yet and that this workflow will create with its first upload. For 0.1.0, `dex-model` is created by
  a manual token upload (see [By hand](#by-hand)), so add its publisher as a normal one after that project exists.
- A personal PyPI account may create at most 4 new projects in any 24 hours
  ([pypi/support#12811](https://github.com/pypi/support/issues/12811)). With N parts, `dex-model` is new project
  N+1: if a split adds more than 4 new projects, the run fails partway once the limit hits. Re-run it the next day;
  the files already up are skipped.

### By hand

The fallback, with a PyPI token, from the same wheels. Parts first, then `dex-model`:

```sh
uv publish dist/model/dex_model_[0-9]*-0.1.0-*.whl
uv publish dist/model/dex_model-0.1.0-py3-none-any.whl
```

Then check a clean install offline from PyPI's files: `uv tool install dex-cli --with dex-model==0.1.0`.

After this first, useful release, request the size increase for `dex-model` on PyPI's support tracker (pypi/support,
"File size limit request"), with the project link, the index (PyPI), the wheel size needed (about 400 MB) and why
(one model file, uploaded only when the model changes). PyPI decides case by case. Once granted, later versions may
use `--single` with `--max-wheel-mib` set to the granted limit; the parts are then no longer needed.

## Pin it in dex-cli

The model and the prompt are trained together, so dex-cli pins one exact version. In `pyproject.toml`:

```diff
 dependencies = [
     "xllamacpp>=2026.11.12361",
+    "dex-model==0.3.0",
 ]
```

The prompt, the tables and the pin belong to one model, so they change in one pull request. Write the shipped tables from
the folder the model was trained on:

```sh
uv run python training/ship_tables.py TABLES
```

Then `uv lock`, and release dex-cli as in CONTRIBUTING.md. Rolling the pin back is a dex-cli release too, with the prompt
and tables of that model.

dex-cli and dex-model share major.minor: dex-cli X.Y.z always pins a dex-model X.Y.w exactly. Patch numbers may
differ, so a dex-cli-only fix ships as a new dex-cli patch on the same pin and never makes users download the model
again (dex-cli 0.3.0 pins dex-model 0.3.0).

## Updating the model

A new model must pass the release gate first (see [Release gate](#release-gate)), then ships as a new
`dex-model` version (and the same version of every part), uploaded as above, plus a dex-cli release that bumps the pin.
A new model bumps the minor (or major) of both, so the next retrained model ships as dex-model 0.2.0 with dex-cli 0.2.0.
Part file names carry the version, so a half-finished upgrade fails loudly ("more than one model" or "part k is
missing") instead of loading mixed parts, and the warm process restarts on the new model (its socket key includes the
model path and inode). If a new version has fewer parts, or moves to `--single`, the old `dex-model-k` packages stay
installed but unused; the release notes should say `pip uninstall dex-model-k` frees the space.

## Rollback

PyPI files can't be replaced. Yank the bad `dex-model` version on PyPI (parts can stay), and release dex-cli with the
pin back on the previous model version, or a new model version. The prompt and tables of that model go back with the pin
(see [Pin it in dex-cli](#pin-it-in-dex-cli)). Going back from 0.3 to the 0.2 model needs the 0.2 code as well.
