# OpenFrogNano SDK

This checkout pins the training engine, task and grading libraries, and Hermes trajectory service for OpenFrogNano. The SDK connects their existing entry points and supplies deployment examples. See [RL readiness](docs/rl-readiness.md) for the tested path and the inputs still needed to reproduce a round.

| Component | Responsibility |
| --- | --- |
| [OpenFrogNano-RL](components/OpenFrogNano-RL) | Molt trainer, agent adapter, model budgets and round recipes |
| [OpenFrogNano-TaskPilot](components/OpenFrogNano-TaskPilot) | Task datasets, Docker image producers, catalog validation and synthetic grading |
| [OpenFrogNano-Hermes](components/OpenFrogNano-Hermes) | Model/tool loop, Docker workspace and patch export |

## Set up

For a published SDK revision, clone with `--recurse-submodules`. After switching SDK revisions, run `git submodule update --init --recursive`. Git records a commit for each component. The initial local revision includes unpublished RL and TaskPilot commits. To clone this revision on the development machine, use the three sibling repositories as submodule mirrors:

```bash
# Run in the directory containing all four OpenFrogNano repositories.
base=$(pwd -P)
opts=(-c protocol.file.allow=always)
for name in OpenFrogNano-RL OpenFrogNano-TaskPilot OpenFrogNano-Hermes; do
  opts+=(-c "url.file://$base/$name.insteadOf=https://github.com/Tiiny-AI/$name.git")
done
git "${opts[@]}" clone --recurse-submodules "$base/OpenFrogNano-SDK" /tmp/openfrognano-sdk-clone
```

Use Python 3.12. On the CPU service host, install the runtime and grading dependencies into a dedicated environment:

```bash
python -m pip install -e 'components/OpenFrogNano-TaskPilot[grader,test]' -e components/OpenFrogNano-Hermes
```

For training, provision the CUDA environment and compatible Ray/vLLM/AutoModel stack for the cluster, then install `components/OpenFrogNano-RL` and `components/OpenFrogNano-TaskPilot` into the worker environment. The shell wrappers select the pinned source via `PYTHONPATH`. Every Ray worker must see the checkouts, Python executable, task bundles and artifact root at the configured paths. Model and grading services can use separate Python environments.

## Workspace layout

| Directory | Contents |
| --- | --- |
| `components/` | Pinned RL, TaskPilot and Hermes source checkouts |
| `models/` | Local input checkpoints, for example `models/Qwen3.5-4B/` |
| `datasets/` | Canonical task bundles such as `datasets/round0/train.jsonl` and `datasets/round0/grading/`, plus evaluation data, recipes and prepared-image catalogs |
| `runs/` | Per-run RL and TaskPilot outputs |

A fresh clone includes empty model, dataset and run directories. Place your existing checkpoints and bundles there or configure their shared absolute paths in `configs/local.env`. Git ignores their contents. The RL launcher accepts a local checkpoint through `MODEL_PATH`; later rounds can read the preceding run's `hf/` export directly.

### Run directories

The SDK stores generated run files under `runs/`, which Git ignores. Each RL launch creates a directory such as `runs/rl/round0-20261206T093000Z-12345/`. It holds the training state (`state/`), HF exports (`hf/`) and adapter artifacts (`rollouts/`). The launcher prints the full path. `--check` performs the preflight without creating a run.

Set `SDK_RUNS_DIR` to a shared absolute directory to place both workloads there. A relative value resolves from the SDK checkout. RL also accepts an explicit `OUT_DIR` and `SWE_ROLLOUT_ARTIFACT_ROOT` for an existing deployment. For distributed RL, make the run path accessible at the same location on the participating hosts and configure the grader's `patch_roots` to cover the rollout artifacts.

TaskPilot preparation and execution use the same named directory, for example `runs/taskpilot/round1-a01/`. Use the same deployment-ready config files and name for both commands:

```bash
scripts/run_taskpilot.sh round1-a01 "$GENERATION_CONFIG" "$RUN_CONFIG" --prepare-only --selection-seed 42
scripts/run_taskpilot.sh round1-a01 "$GENERATION_CONFIG" "$RUN_CONFIG"
```

Preparation creates the directory and freezes its inputs. Choose a new name for another attempt.

### Export selected tasks for RL

After a TaskPilot round, export its admitted revisions into a canonical synthetic training bundle. From the SDK root:

```bash
python3 scripts/export_taskpilot_selected.py runs/taskpilot/round1-a01/selected --output datasets/round1 --dry-run
python3 scripts/export_taskpilot_selected.py runs/taskpilot/round1-a01/selected --output datasets/round1
```

Use `datasets/round1/train.jsonl` for `TRAIN_DATASET` and its parent directory for `SYNTHESISED_TASKS_ROOT`. Solver inputs live in `train.jsonl`; the grader reads `grading/<task_id>/grading.json` and `hidden-tests.patch`. Keep recipes and prepared-image catalogs in sibling directories. The exporter can merge multiple selected directories, skips identical tasks on rerun, and reports conflicts for an existing task ID.

## SDK commands

| Command | Purpose |
| --- | --- |
| `scripts/run_taskpilot.sh` | Prepare or execute a named task synthesis and calibration round. |
| `scripts/export_taskpilot_selected.py` | Turn admitted TaskPilot revisions into a dataset for training and grading. |
| `scripts/run_rl.sh` | Run the preflight and launch RL round 0, 1 or 2. Use `--check` for preflight alone. |
| `scripts/prepare_training_images.sh` | Build the Docker images and catalog for training tasks on the training Docker host. |
| `scripts/prepare_verified_images.sh` | Build the Docker images and catalog for SWE-bench Verified on the evaluation Docker host. |
| `scripts/start_train_hermes.sh` | Start the HTTP service that executes the model's tools in the training containers. |

The launchers load the shared checkout paths and deployment settings from `scripts/lib/environment.sh`; the RL launcher invokes `scripts/lib/check_rl.py` to check inputs and services.

## Prepare and launch

Copy [rl.env](configs/examples/rl.env) to `configs/local.env`, set paths and service addresses, then export `SDK_CONFIG="$PWD/configs/local.env"`. This is a trusted shell configuration file. Set `PYTHON` per host if the default Python is outside its environment.

1. Supply one solver JSONL per split. Synthetic training uses a canonical task bundle with `train.jsonl` and `grading/<task_id>/{grading.json,hidden-tests.patch}`. Only the prompt and task enter the policy context. Pin every source image by digest and make the image available on its Docker hosts.
2. On the training Docker host, set the destination catalog, then run `scripts/prepare_training_images.sh --dry-run` followed by `scripts/prepare_training_images.sh --workers 1`. Special training recipes use `TRAIN_RECIPES`. On the Verified Docker host, use `scripts/prepare_verified_images.sh --dry-run` followed by `scripts/prepare_verified_images.sh --workers 1` with explicit evaluation data and registry. Increase concurrency to fit your host. Artifacts and caches belong outside Git.
3. Copy `components/OpenFrogNano-Hermes/configs/rollout.yaml` to a dedicated `$HERMES_HOME/config.yaml`. Set the bearer token, then start `scripts/start_train_hermes.sh`. When using a named egress policy, provision its Docker network and proxy on the service host first.
4. On a dedicated grading host, adapt [synthetic-grader.toml](configs/examples/synthetic-grader.toml). Provide the pinned SWE harness, create the shared patch directory and align the dataset alias and paths with the RL workers. Start `python -m swe_grader serve /absolute/path/to/grader.toml`. Use a single host-wide grader lock on this host. For benchmark scoring and optional Verified eval services, see [RL readiness](docs/rl-readiness.md).
5. On the driver, run `scripts/run_rl.sh 0 --check`, then `scripts/run_rl.sh 0`. The first command reads inputs and queries service health. The second invokes the pinned Molt recipe. For rounds 1 and 2 select the correct split and set `MODEL_PATH` to the previous round's HF export (`$OUT_DIR/hf`). Omit `EVAL_DATASET` for training without Verified evaluation.

Training image preparation is optional when the original pinned image and initialization work. Prepared catalogs are local to their Docker hosts. Configure the dispatch-side Docker target as a reachable SSH host or as `local` if dispatch uses that same daemon. Set the shared artifact group permissions for the RL adapter's `users` group.

## Tests

Run the recipe checks in the training Python environment:

```bash
PYTHONPATH="$PWD/components/OpenFrogNano-RL:$PWD/components/OpenFrogNano-TaskPilot/src" \
  python -m pytest -q tests/integration
```

To include a Docker training episode, supply `SDK_SMOKE_DATASET` (a canonical synthetic bundle whose first row is the fixture), `SDK_SMOKE_CATALOG` (containing that row), and `SDK_SMOKE_HARNESS` (the pinned SWE harness root). Set `SDK_SMOKE_HERMES_PYTHON` when using a separate Hermes environment. Install the TaskPilot grader extra on the test host. The test starts private loopback services, runs the actual RL adapter with deterministic model replies, checks that its patch reaches the Docker grader, and closes the services. No Ray job is submitted.
