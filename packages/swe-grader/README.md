# OpenFrogNano SWE grader

## Synthetic task grading

TaskPilot and RL use the `swe_grader` protocol and HTTP client to grade synthetic tasks. Install the `server` extra on a Docker grading host and start the service with `python -m swe_grader serve /path/to/grader.toml`. The service uses the installed OpenFrogNano harness by default. Set `harness_root` to select a particular source checkout.

## Benchmark scoring

RL sends patches for SWE-bench Verified and SWE-rebench to `POST /score`. The service checks the instance, base commit, image digest and patch SHA against a qualified manifest, then runs the SDK harness in a subprocess. It returns a binary reward for completed evaluations and a separate error for infrastructure failures.

From the SDK root, install the scoring packages on the Docker host:

```bash
python -m pip install ./packages/swe-harness ./packages/swe-sandbox './packages/swe-grader[server]'
```

For asynchronous RL evaluation, start the service with the RL cancellation wrapper. The command below uses the RL checkout on the scoring host. If RL is installed, it can run from any directory without setting `PYTHONPATH`.

```bash
PYTHONPATH="$PWD/components/OpenFrogNano-RL${PYTHONPATH:+:$PYTHONPATH}" \
  python -m molt.cli.eval_service --kind scorer --module swe_grader.benchmark.server -- \
  --manifest "$EVALUATOR_MANIFEST" --eligible-ids "$ELIGIBLE_IDS" \
  --host 127.0.0.1 --port 8769 --output-root "$SCORING_OUTPUT"
```

For standalone scoring, use `python -m swe_grader.benchmark.server` with the same scorer arguments. Set `SWE_REWARD_SERVER_URL` on Verified workers or `SWE_TRAIN_REWARD_SERVER_URL` on SWE-rebench workers to the reachable service address. Supply the qualified task IDs, pinned images and any prepared catalog or isolated test network required by the manifest.
