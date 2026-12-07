# OpenFrogNano-SDK

[![Dataset](https://img.shields.io/badge/Dataset-Tiiny%2FOpenFrogNano--Tasks-blue)](https://huggingface.co/datasets/Tiiny/OpenFrogNano-Tasks)
[![Model](https://img.shields.io/badge/HuggingFace-Tiiny%2FOpenFrogNano--4B-yellow)](https://huggingface.co/Tiiny/OpenFrogNano-4B)

**OpenFrogNano-SDK** is the shared workspace for training **OpenFrogNano** coding agents with Loop RL (*OpenFrogNano: Training 4B Coding Agents via Loop RL*, Tiiny AI). It pins the RL, TaskPilot and Hermes repositories, provides the SWE grading and sandbox packages they share, and puts each run's inputs and outputs in predictable locations.

To train on the released tasks, start with [Run RL](#run-rl). To create tasks calibrated against your own solver checkpoint, start with [Run TaskPilot](#run-taskpilot). Run the commands below from the SDK root.

---

## How the Components Work Together

| Component | Responsibility |
| --- | --- |
| [OpenFrogNano-TaskPilot](https://github.com/Tiiny-AI/OpenFrogNano-TaskPilot) | A teacher writes an issue, tests and a reference fix against a real repository. TaskPilot validates the task, measures its difficulty with the current solver and records which tasks to admit. |
| [OpenFrogNano-Hermes](https://github.com/Tiiny-AI/OpenFrogNano-Hermes) | Runs a teacher or solver episode against a model endpoint. Tool calls share a Docker workspace. Hermes returns the conversation, termination reason and requested patches or artifacts. |
| [OpenFrogNano-RL](https://github.com/Tiiny-AI/OpenFrogNano-RL) | Molt schedules rollouts, sends SWE tasks to Hermes, obtains patch scores from the grader and updates the policy. Its three training recipes own the round-specific parameters and checkpoint schedule. |

The packages under `packages/` serve both TaskPilot and RL. **swe-sandbox** prepares repository images and records their identities in catalogs. **swe-harness** supplies the benchmark runner, test specifications and result parsers. **swe-grader** exposes the grading service that runs the appropriate tests and returns a verdict for a specific patch.

A Loop RL round connects these pieces through files. TaskPilot writes admitted revisions to `selected/`. The SDK exports them into a training bundle containing `train.jsonl` and `grading/<task_id>/`. RL consumes that bundle and exports a Hugging Face checkpoint that can serve as the solver for the next TaskPilot round.

---

## Repository Layout

```text
OpenFrogNano-SDK/
├── components/                 # Git submodules pinned by the SDK
│   ├── OpenFrogNano-RL/        # Molt and recipes/run_round{0,1,2}.sh
│   ├── OpenFrogNano-TaskPilot/ # Task generation, validation and calibration
│   └── OpenFrogNano-Hermes/    # Model and tool execution in Docker
├── packages/                   # Shared source packages maintained in the SDK
│   ├── swe-sandbox/
│   ├── swe-harness/
│   └── swe-grader/
├── configs/examples/           # RL environment and synthetic grader templates
├── scripts/                    # Launchers, image preparation and dataset conversion
├── models/                     # Local model checkpoints
├── datasets/                   # Training bundles, evaluation inputs and image catalogs
├── runs/                       # Per-run outputs under rl/ and taskpilot/
└── tests/                      # SDK integration smoke test
```

Git ignores the contents of `models/`, `datasets/` and `runs/`. Use shared absolute paths when services run on different machines. Set `SDK_RUNS_DIR` to put both kinds of runs on another filesystem.

---

## Installation

Clone the workspace with its pinned components.

```bash
git clone --recurse-submodules https://github.com/Tiiny-AI/OpenFrogNano-SDK.git
cd OpenFrogNano-SDK
```

After switching SDK revisions, run `git submodule update --init --recursive` to select the matching component commits.

Use Python 3.12. On Docker hosts running Hermes or the grader, install the shared packages and service adapters from the checkout:

```bash
python -m pip install -e packages/swe-harness -e packages/swe-sandbox \
  -e 'packages/swe-grader[server]' -e 'components/OpenFrogNano-Hermes[swe]' \
  -e components/OpenFrogNano-TaskPilot
```

On the driver and GPU workers, start with a compatible CUDA, PyTorch, Ray, vLLM and NeMo AutoModel environment. Install RL and the shared clients there. Include TaskPilot on hosts running its driver or solver workers.

```bash
python -m pip install -e packages/swe-grader -e packages/swe-sandbox \
  -e 'components/OpenFrogNano-RL[swe]' -e components/OpenFrogNano-TaskPilot
```

The launchers select the pinned source and load deployment settings from the shell file named by `SDK_CONFIG`. Keep a local copy of the template on each host and edit its paths and private service addresses. Use the same checkout, checkpoint, dataset and output paths wherever workers share files.

```bash
cp -n configs/examples/rl.env configs/local.env
export SDK_CONFIG="$PWD/configs/local.env"
```

---

## Run RL

**1. Prepare the training bundle.** Use a bundle exported by TaskPilot, or convert a released Parquet split. For the latter, set `TASK_PARQUET` to the downloaded split and `IMAGE_LOCK` to a JSON mapping its Docker image tags to verified `repository@sha256:…` references for Linux/amd64. Use a new output directory and install `pyarrow` in the conversion environment. [Official task splits](https://huggingface.co/datasets/Tiiny/OpenFrogNano-Tasks)

```bash
python scripts/materialize_hf_tasks.py "$TASK_PARQUET" \
  --image-lock "$IMAGE_LOCK" --output datasets/round0
```

**2. Configure the services.** Set `TRAIN_DATASET` to the bundle's `train.jsonl` and `SYNTHESISED_TASKS_ROOT` to its parent. The training workers, Hermes host and grader must agree on image identities and artifact paths. [Example RL environment](configs/examples/rl.env)

| Where | What to configure |
| --- | --- |
| Training Hermes host | Copy `components/OpenFrogNano-Hermes/configs/rollout.yaml` to the configured `$HERMES_HOME/config.yaml`. Set `HERMES_TRAJECTORY_SERVER_TOKEN` on the service and its clients, choose a reachable `HERMES_HOST`, then run `scripts/start_train_hermes.sh`. Workers connect through `HERMES_TRAIN_SERVER_URL`. |
| Synthetic grader host | Copy the grader template to a local TOML file. Match the dataset alias to `SYNTHESISED_DATASET` and include the workers' rollout artifact directory in `patch_roots`. Start `python -m swe_grader serve "$GRADER_CONFIG"` and set `SYNTHESISED_GRADER_URL` on the driver. [Grader template](configs/examples/synthetic-grader.toml) |
| Ray cluster and evaluation hosts | Assign the training, rollout and dedicated evaluation GPU roles. The default asynchronous Verified evaluation also needs `EVAL_DATASET`, an evaluation Hermes service and a benchmark scorer with cancellation support. [RL deployment recipe](https://github.com/Tiiny-AI/OpenFrogNano-RL/blob/main/recipes/README.md#running-a-round) · [Benchmark scorer](packages/swe-grader/README.md#benchmark-scoring) |

If the original pinned training images already initialize successfully, use them directly. For prepared images, set the catalog paths and Docker targets in the environment template. On the appropriate Docker host, inspect the plan with `scripts/prepare_training_images.sh --dry-run` or `scripts/prepare_verified_images.sh --dry-run`, then run the command without `--dry-run` to build the images. Verified preparation also requires the qualified recipe registry in `VERIFIED_RECIPES`.

**3. Check and launch from the Ray driver.** The preflight validates inputs and queries service endpoints before creating a run. Round 0 defaults to `Qwen/Qwen3.5-4B`. For rounds 1 and 2, change the round number, select that round's dataset and set `MODEL_PATH` to the previous round's HF export.

```bash
scripts/run_rl.sh 0 --check
scripts/run_rl.sh 0
```

The launcher prints the run directory, normally `runs/rl/round0-<timestamp>-<pid>/`. Look in `state/` for resumable training state, `hf/` for the final model export and `rollouts/` for SWE artifacts. All three recipes default to parallel startup and asynchronous evaluation. Set `EVAL_EXECUTION=sync` for inline evaluation or `EVAL_EXECUTION=off` for a training-only run.

---

## Run TaskPilot

**1. Prepare the inputs.** Provide a teacher model endpoint and a solver checkpoint served through TaskPilot's Molt/vLLM runtime. On the Docker hosts, use `taskpilot.adapters.generator_server` for the teacher and `taskpilot.adapters.hermes_server` for the solver, each with its own `HERMES_HOME/config.yaml`. Point both TaskPilot configurations at the same grader. Prepare the repository environment pool from a source dataset containing `selected/manifest.json`. The command returns the environment index path and SHA-256 for the run configuration. [TaskPilot configuration guide](https://github.com/Tiiny-AI/OpenFrogNano-TaskPilot/blob/main/README.md#configure-a-round)

```bash
taskpilot prepare-shared-generation-pool "$SOURCE_DATASET" "$PWD/runs/taskpilot/shared/environment-pool"
```

**2. Configure and freeze a named round.** Keep editable config copies outside the round output directory. Set `run_id` to the chosen name in both templates and match their teacher settings, grader endpoint and concurrency limits. Fill in the solver checkpoint, environment and prompt references, and deployment-specific resource settings before freezing. [Generation template](https://github.com/Tiiny-AI/OpenFrogNano-TaskPilot/blob/main/configs/generation.toml) · [Run template](https://github.com/Tiiny-AI/OpenFrogNano-TaskPilot/blob/main/configs/run.toml)

```bash
name=round1-a01
settings="$PWD/runs/settings/$name"
mkdir -p "$settings"
cp components/OpenFrogNano-TaskPilot/configs/{generation,run}.toml "$settings/"
# Edit both copies before running the following commands.
taskpilot check-generation-config "$settings/generation.toml"
taskpilot freeze-run-config "$settings/run.toml" "$settings/run.json"
scripts/run_taskpilot.sh "$name" "$settings/generation.toml" "$settings/run.json" \
  --prepare-only --selection-seed 42
```

**3. Run and export.** Preparation creates `runs/taskpilot/round1-a01/` and records the frozen inputs. In the grader TOML, add a `[[resource_scopes]]` table for each entry listed under `grader_resource_scopes` in `prepared.json`. Execute with the same name and inputs. The round writes its outcome to `summary.json` and admitted revisions to `selected/`.

```bash
scripts/run_taskpilot.sh "$name" "$settings/generation.toml" "$settings/run.json"
python scripts/export_taskpilot_selected.py "runs/taskpilot/$name/selected" --output datasets/round1 --dry-run
python scripts/export_taskpilot_selected.py "runs/taskpilot/$name/selected" --output datasets/round1
```

These paths assume the default `runs/` directory. For the next training round, point the RL environment and grader at `datasets/round1/` and set `MODEL_PATH` to the preceding checkpoint.

---

## Running Tests

On a configured Docker host, use a canonical fixture bundle and its prepared training image catalog. The test starts local Hermes and grader services, sends deterministic model replies through the RL adapter, and checks that the grader receives the patch exported from the task container.

```bash
SDK_SMOKE_DATASET="/path/to/fixture-bundle" \
SDK_SMOKE_CATALOG="/path/to/prepared-catalog.json" \
PYTHONPATH="$PWD/components/OpenFrogNano-RL:$PWD/packages/swe-grader/src:$PWD/packages/swe-sandbox/src:$PWD/packages/swe-harness" \
  python -m pytest -q tests/test_training_episode.py
```

Use a training environment with `pytest` and the grader's `server` extra installed. Set `SDK_SMOKE_HERMES_PYTHON` if Hermes has its own Python environment.

---

## Citation

```bibtex
@article{zhang2026openfrognano,
  title   = {OpenFrogNano: Training 4B Coding Agents via Loop RL},
  author  = {Zhang, Shuhuai and Song, Yixin and Mi, Zeyu},
  year    = {2026},
  note    = {Tiiny AI Technical Report}
}
```

## License & Notices

Each component and shared package carries its own license and attribution. RL and TaskPilot use Apache-2.0. Hermes includes MIT and Apache-2.0 code. [RL license and notices](https://github.com/Tiiny-AI/OpenFrogNano-RL/blob/main/README.md#license--notices) · [TaskPilot license](https://github.com/Tiiny-AI/OpenFrogNano-TaskPilot/blob/main/LICENSE) · [Hermes notices](https://github.com/Tiiny-AI/OpenFrogNano-Hermes/blob/main/NOTICE)

The shared grader and sandbox use Apache-2.0. The SWE harness retains the MIT license of its upstream implementation. [Grader license](packages/swe-grader/LICENSE) · [Sandbox license](packages/swe-sandbox/LICENSE) · [Harness provenance](packages/swe-harness/UPSTREAM.md)
