#!/usr/bin/env python3
"""Reusable driver for the official SWE-rebench scoring harness (SWE-bench-fork).

Runs the *stock* fork evaluation path (swebench.harness.run_evaluation.run_instances
-> run_instance -> eval.sh -> swebench.harness.grading.get_eval_report) against
pre-published images in a registry, with:

  * no image builds          (namespace != None => TestSpec.is_remote_image)
  * no network in the grader (docker container network_mode="none")
  * no host bind mounts      (the fork uses put_archive; asserted here)
  * no dataset download      (local .jsonl passed as dataset_name)
  * no image deletion        (remove_image is neutralised; hard requirement)

Two things are worked around at driver level, *without editing the fork*:

  1. run_evaluation.main() drops predictions whose model_patch is empty
     (get_dataset_from_preds -> empty_patch_ids). The base run needs exactly
     that, so we call run_instances() directly and skip that filter.
  2. run_evaluation.main() calls build_env_images() when namespace is None,
     which would try to build/conda-install. We never go through main().

Usage:
  python -m swe_grader.benchmark.driver --fork <path> --dataset-jsonl <path> --predictions <jsonl>
                   --instance-ids <file> --run-id <id>
                   --namespace 192.168.16.3:5000/swerebench
                   --instance-image-tag baseline1-20260921
                   --out results.json
"""
from __future__ import annotations

import argparse
import hashlib
import os
import json
import platform
import re
import sys
import time
from pathlib import Path

from .verified_environment import adapt_verified_script, official_test_setup_failed, scoring_resources
from .verified_network_fixture import fixture_hosts
from .verified_network_setup import configure_network_fixture
from .verified_tarpit import CASE as TARPIT_CASE, inspect_tarpit

_driver_start = time.monotonic()

ap = argparse.ArgumentParser()
ap.add_argument("--fork", help="override the installed OpenFrogNano harness with a source directory")
ap.add_argument("--dataset-jsonl",
                help="local dataset .jsonl already in fork format (see make-dataset.py)")
ap.add_argument("--parquet",
                help="instead of --dataset-jsonl: SWE-rebench parquet; rows are extracted here")
ap.add_argument("--predictions", required=True, help="predictions .json/.jsonl")
ap.add_argument("--instance-ids", required=True, help="file, one id per line")
ap.add_argument("--run-id", required=True)
ap.add_argument("--namespace", default=None,
                help="e.g. 192.168.16.3:5000/swerebench; None disables remote-image mode")
ap.add_argument("--instance-image-tag", default="latest")
ap.add_argument("--max-workers", type=int, default=2)
ap.add_argument("--timeout", type=int, default=1800)
ap.add_argument("--out", required=True)
ap.add_argument("--cpus", default="2")
ap.add_argument("--memory", default="4g")
ap.add_argument("--pids-limit", default="256")
ap.add_argument("--network-none", dest="network_none", action="store_true", default=True)
ap.add_argument("--allow-network", dest="network_none", action="store_false")
ap.add_argument("--exclude-completed", action="store_true", default=False,
                help="skip instances whose report.json already exists")
ap.add_argument("--offline", dest="offline", action="store_true", default=True,
                help="block all TCP in this process and stub the fork's GitHub fetches")
ap.add_argument("--allow-host-network", dest="offline", action="store_false")
ap.add_argument("--image-ref")
ap.add_argument("--source", choices=['SWE-rebench', 'SWE-bench_Verified'], default='SWE-rebench')
ap.add_argument("--empty-patch-noop", action='store_true', help='Environment admission only; requires empty predictions')
ap.add_argument('--defer-cleanup', action='store_true', help='Scorer owns cleanup after this business execution exits')
a = ap.parse_args()
if a.defer_cleanup and (not a.image_ref or a.max_workers != 1):
    ap.error('--defer-cleanup requires one pinned --image-ref and --max-workers 1')

if a.fork is None:
    from openfrognano_swe_harness import harness_root
    FORK = harness_root()
else:
    FORK = Path(a.fork).resolve()
sys.path.insert(0, str(FORK))

# --------------------------------------------------------- offline enforcement
# The fork fetches requirements.txt / environment.yml from raw.githubusercontent.com
# while *constructing* a TestSpec (test_spec/python.py: get_requirements_by_commit).
# That content only ever feeds the env-image build script, which is skipped entirely
# when the instance image is remote (prebuilt). So offline we stub those two helpers
# and block every non-AF_UNIX connect in this process to prove nothing else dials out.
NET_BLOCKED = []
PATCH_STUBS = []

if a.offline:
    import socket

    _real_connect = socket.socket.connect

    def _guarded_connect(self, address, *args, **kwargs):
        if self.family == socket.AF_UNIX:      # docker daemon socket
            return _real_connect(self, address, *args, **kwargs)
        NET_BLOCKED.append(str(address))
        raise OSError(f"[offline] outbound network blocked: {address}")

    socket.socket.connect = _guarded_connect

import docker  # noqa: E402
from docker.models.containers import ContainerCollection  # noqa: E402
from docker.models.images import ImageCollection  # noqa: E402


def _no_image_pull(*args, **kwargs):
    raise RuntimeError('Harness requires preloaded images; implicit pulls are forbidden')


# Keep this invariant even if an image disappears after the initial inspection.
ImageCollection.pull = _no_image_pull

from swebench.harness import run_evaluation as RE  # noqa: E402
from swebench.harness.constants import (  # noqa: E402
    KEY_INSTANCE_ID, KEY_MODEL, KEY_PREDICTION, LOG_REPORT, RUN_EVALUATION_LOG_DIR,
)
from swebench.harness.test_spec.test_spec import make_test_spec  # noqa: E402
from swebench.harness.utils import get_predictions_from_file, load_swebench_dataset  # noqa: E402
from swebench.harness.test_spec import python as spec_python  # noqa: E402

setup_timings_sec = {"startup_imports": round(time.monotonic() - _driver_start, 3)}
_payload_start = time.monotonic()

# ---------------------------------------------------------------- hard guards
AUDIT = {"created_containers": [], "removed_images_attempted": []}
EVALUATION_ERRORS = {}
_EvaluationError = RE.EvaluationError


class RecordedEvaluationError(_EvaluationError):
    """Record harness control-flow errors without inferring them from test stdout."""
    def __init__(self, instance_id, message, logger):
        if message.startswith(RE.APPLY_PATCH_FAIL + ":"):
            EVALUATION_ERRORS[instance_id] = "patch_apply_failed"
        elif message.startswith("Test timed out after "):
            EVALUATION_ERRORS[instance_id] = "test_timeout"
        else:
            EVALUATION_ERRORS[instance_id] = "evaluation_error"
        super().__init__(instance_id, message, logger)


RE.EvaluationError = RecordedEvaluationError

if a.offline:
    def _no_fetch_by_commit(repo, commit, reqs_paths=None):
        PATCH_STUBS.append(f"by_commit:{repo}@{commit}")
        return ""

    def _no_fetch_env_yml(repo, commit, env_name, reqs_paths=None):
        PATCH_STUBS.append(f"env_yml:{repo}@{commit}")
        return ""

    spec_python.get_requirements_by_commit = _no_fetch_by_commit
    spec_python.get_environment_yml_by_commit = _no_fetch_env_yml
    AUDIT["offline_stubs"] = "test_spec.python.get_{requirements,environment_yml}_by_commit -> ''"
    # Same None-tolerant shim already validated in base-smoke: the official
    # helper tuple(None) crashes before reaching the offline build-only stub.
    def _tolerant_get_requirements(instance):
        commit = instance.get("environment_setup_commit", instance["base_commit"])
        reqs_paths = (instance.get("install_config") or {}).get("reqs_path")
        return spec_python.get_requirements_by_commit(instance["repo"], commit, reqs_paths)

    spec_python.get_requirements = _tolerant_get_requirements
    AUDIT["get_requirements_workaround"] = "None-tolerant; prebuilt images only, no evaluation changes"

if a.network_none:
    _orig_create = ContainerCollection.create

    def _guarded_create(self, *args, **kwargs):
        # enforce isolation regardless of what the fork asked for
        kwargs["network_mode"] = "none"
        kwargs.pop("network", None)
        kwargs.pop("volumes", None)          # no host mounts, ever
        kwargs.pop("volumes_from", None)
        kwargs.pop("links", None)
        kwargs["cpu_count"] = None           # use nano_cpus / cpus below
        kwargs["nano_cpus"] = int(float(a.cpus) * 1e9)
        kwargs["mem_limit"] = a.memory
        kwargs["pids_limit"] = int(a.pids_limit)
        if a.source == "SWE-bench_Verified" and len(dataset) == 1:
            instance = dataset[0]["instance_id"]
            _, thread_env = scoring_resources(instance)
            if thread_env:
                kwargs["environment"] = {**(kwargs.get("environment") or {}), **thread_env}
            fixture = fixture_hosts(instance)
            if fixture:
                kwargs["extra_hosts"] = fixture
                AUDIT["verified_fixture_hosts"] = fixture
            if instance == TARPIT_CASE:
                network_id = inspect_tarpit(self.client)
                kwargs["network_mode"] = network_id
                AUDIT["verified_tarpit_network_id"] = network_id
        c = _orig_create(self, *args, **kwargs)
        try:
            attrs = self.client.api.inspect_container(c.id)
            AUDIT["created_containers"].append({
                "name": c.name,
                "network_mode": attrs["HostConfig"].get("NetworkMode"),
                "networks": sorted((attrs.get("NetworkSettings") or {}).get("Networks", {})),
                "mounts": attrs.get("Mounts") or [],
                "nano_cpus": attrs["HostConfig"].get("NanoCpus"),
                "memory": attrs["HostConfig"].get("Memory"),
                "pids_limit": attrs["HostConfig"].get("PidsLimit"),
            })
        except Exception as exc:  # never let audit break the run
            AUDIT["created_containers"].append({"name": c.name, "audit_error": str(exc)})
        return c

    ContainerCollection.create = _guarded_create

# never delete images: explicit requirement of this experiment
_orig_remove_image = RE.remove_image


def _protected_remove_image(client, image_id, logger=None):
    AUDIT["removed_images_attempted"].append(str(image_id))
    return None


RE.remove_image = _protected_remove_image

# ------------------------------------------------------------------- payload
instance_ids = [l.strip() for l in Path(a.instance_ids).read_text().splitlines() if l.strip()]

if not a.dataset_jsonl:
    if not a.parquet:
        raise SystemExit("need --dataset-jsonl or --parquet")
    import pyarrow.parquet as pq

    PARQUET_FIELDS = [
        "instance_id", "repo", "version", "base_commit", "problem_statement",
        "hints_text", "test_patch", "patch", "FAIL_TO_PASS", "PASS_TO_PASS",
        "install_config", "docker_image", "environment_setup_commit",
        "image", "eval_script", "log_parser", "eval_type",
    ]
    rows = {r["instance_id"]: r for r in pq.read_table(a.parquet).to_pylist()}
    missing = [i for i in instance_ids if i not in rows]
    if missing:
        raise SystemExit(f"instance ids not in parquet: {missing}")
    a.dataset_jsonl = str(Path(f"{a.run_id}.dataset.jsonl").resolve())
    with open(a.dataset_jsonl, "w") as f:
        for i in instance_ids:
            r = rows[i]
            o = {k: r[k] for k in PARQUET_FIELDS if k in r}
            o["FAIL_TO_PASS"] = list(o.get("FAIL_TO_PASS") or [])
            o["PASS_TO_PASS"] = list(o.get("PASS_TO_PASS") or [])
            f.write(json.dumps(o) + "\n")
    print(f"[driver] extracted {len(instance_ids)} rows -> {a.dataset_jsonl}")
predictions = get_predictions_from_file(a.predictions, a.dataset_jsonl, "test")
predictions = {p[KEY_INSTANCE_ID]: p for p in predictions}
dataset = load_swebench_dataset(a.dataset_jsonl, "test", instance_ids)

if a.exclude_completed:
    keep = []
    for inst in dataset:
        iid = inst[KEY_INSTANCE_ID]
        pred = predictions.get(iid)
        if pred is None:
            continue
        rp = RUN_EVALUATION_LOG_DIR / a.run_id / pred[KEY_MODEL].replace("/", "__") / iid / LOG_REPORT
        if not rp.exists():
            keep.append(inst)
    dataset = keep
    print(f"[driver] {len(dataset)} instances left after --exclude-completed")

if a.empty_patch_noop:
    if any((p.get(KEY_PREDICTION) or '').strip() for p in predictions.values()):
        raise SystemExit('--empty-patch-noop refuses nonempty predictions')
    RE.GIT_APPLY_CMDS = ['true'] + list(RE.GIT_APPLY_CMDS)
    AUDIT['empty_patch_noop'] = True

if a.image_ref and len(dataset) != 1:
    raise SystemExit('--image-ref requires exactly one instance')
if a.image_ref:
    if not re.fullmatch(r'[^\s@]+@sha256:[0-9a-f]{64}', a.image_ref):
        raise SystemExit('--image-ref must be pinned by sha256')
    from swebench.harness.test_spec.test_spec import TestSpec
    TestSpec.instance_image_key = property(lambda self: a.image_ref)

if a.source == 'SWE-bench_Verified':
    from .swe_verified_spec import make_verified_spec
    make_test_spec = make_verified_spec

prepared_benchmark = None
if (a.source == 'SWE-rebench' and a.image_ref) or os.environ.get('SWE_SANDBOX_WORKFLOW') or (a.source == 'SWE-bench_Verified' and os.environ.get('SWE_SANDBOX_EVAL_CATALOG')):
    from swe_sandbox.benchmark import prepared_benchmark_environment
    prepared_benchmark = prepared_benchmark_environment(
        a.image_ref, dataset[0]['base_commit'], evaluation=a.source == 'SWE-bench_Verified')
    if prepared_benchmark is not None:
        TestSpec.instance_image_key = property(lambda self: prepared_benchmark[0]['image_id'])

# verify image keys line up with what we actually pulled, before running anything
setup_timings_sec["prepare_payload"] = round(time.monotonic() - _payload_start, 3)
_stage_start = time.monotonic()
specs = [make_test_spec(i, namespace=a.namespace, instance_image_tag=a.instance_image_tag)
         for i in dataset]
if prepared_benchmark or a.source == 'SWE-bench_Verified':
    from dataclasses import dataclass, fields
    from swe_sandbox.benchmark import adapt_eval_script
    @dataclass
    class PreparedTestSpec(TestSpec):
        prepared_eval_script: str = ''
        @property
        def eval_script(self):
            return self.prepared_eval_script
    adapted = []
    for row, spec in zip(dataset, specs, strict=True):
        original = spec.eval_script
        script = adapt_eval_script(original, prepared_benchmark[2]) if prepared_benchmark else original
        if a.source == 'SWE-bench_Verified':
            script = adapt_verified_script({**row, 'eval_script': script})
            if fixture_hosts(row['instance_id']) and (not a.network_none or len(dataset) != 1):
                raise ValueError("Verified loopback fixture requires one network-isolated score invocation")
            script = configure_network_fixture(row['instance_id'], script)
        adapted.append(PreparedTestSpec(**{f.name: getattr(spec, f.name) for f in fields(TestSpec)}, prepared_eval_script=script))
        if prepared_benchmark:
            AUDIT['prepared_environment'] = dict(key=prepared_benchmark[0]['key'], source_image_ref=a.image_ref,
                execution_image_id=prepared_benchmark[0]['image_id'],
                original_eval_script_sha256=hashlib.sha256(original.encode()).hexdigest(),
                execution_eval_script_sha256=hashlib.sha256(script.encode()).hexdigest())
    specs = adapted
setup_timings_sec["build_specs"] = round(time.monotonic() - _stage_start, 3)
_stage_start = time.monotonic()
client = docker.from_env()
image_keys = {s.instance_image_key for s in specs}
missing = set()
fixed_prepared_images = bool(prepared_benchmark and os.environ.get("SWE_SANDBOX_EVAL_IMAGE_RECEIPT"))
for image_key in ([] if fixed_prepared_images else image_keys):
    try:
        client.images.get(image_key)  # inspect only this image; never pulls
    except docker.errors.ImageNotFound:
        missing.add(image_key)
setup_timings_sec["inspect_images"] = round(time.monotonic() - _stage_start, 3)
print(f"[driver] run_id={a.run_id} namespace={a.namespace} tag={a.instance_image_tag}")
print(f"[driver] setup_timings_sec={setup_timings_sec}")
for s in specs:
    have = s.instance_image_key not in missing
    print(f"[driver]   {s.instance_id:38s} -> {s.instance_image_key}  local={have}")
if missing:
    raise SystemExit(
        "ERROR: images not present locally, refusing to run (would require a pull/build):\n  "
        + "\n  ".join(sorted(missing)))

if fixed_prepared_images:
    from .swe_direct_prepared import direct_builder
    RE.build_container = direct_builder(RE, image_keys)
    AUDIT['fixed_prepared_images'] = sorted(image_keys)

# --------------------------------------------------------------------- run
if platform.system() == "Linux":
    import resource
    resource.setrlimit(resource.RLIMIT_NOFILE, (4096, 4096))

t0 = time.time()
print(f"[driver] run_instances_start_unix={t0:.3f}", flush=True)
from docker.models.containers import Container
from .swe_patch_encoding import utf8_git_diff_logs, deferred_container_cleanup

cleanup_names = {f'sweb.eval.{s.instance_id.lower()}.{a.run_id}' for s in specs} if a.defer_cleanup else None
with utf8_git_diff_logs(Container), deferred_container_cleanup(RE, cleanup_names) as deferred:
    RE.run_instances(
        predictions,
        specs,
        cache_level="none",
        clean=False,
        force_rebuild=False,
        max_workers=a.max_workers,
        run_id=a.run_id,
        timeout=a.timeout,
        namespace=a.namespace,
        instance_image_tag=a.instance_image_tag,
        rewrite_reports=False,
        prechecked_images=image_keys,
    )
AUDIT['deferred_cleanup'] = deferred
wall = time.time() - t0
print(f"[driver] run_instances_wall_sec={wall:.3f}", flush=True)

# ------------------------------------------------------------------ results
out = {
    "source": a.source,
    "run_id": a.run_id,
    "fork": str(FORK),
    "dataset_jsonl": str(Path(a.dataset_jsonl).resolve()),
    "predictions": str(Path(a.predictions).resolve()),
    "namespace": a.namespace,
    "instance_image_tag": a.instance_image_tag,
    "max_workers": a.max_workers,
    "timeout_sec": a.timeout,
    "network_none": a.network_none and "verified_tarpit_network_id" not in AUDIT,
    "offline": a.offline,
    "wall_sec": round(wall, 1),
    "run_instances_start_unix": round(t0, 3),
    "setup_timings_sec": setup_timings_sec,
    "audit": dict(AUDIT, network_attempts_blocked=NET_BLOCKED, github_fetch_stubs=PATCH_STUBS),
    "instances": [],
}

for spec in specs:
    iid = spec.instance_id
    pred = predictions.get(iid)
    if pred is None:
        continue
    log_dir = RUN_EVALUATION_LOG_DIR / a.run_id / pred[KEY_MODEL].replace("/", "__") / iid
    entry = {
        "instance_id": iid,
        "instance_image_key": spec.instance_image_key,
        "model_name_or_path": pred[KEY_MODEL],
        "gold_patch": pred.get(KEY_PREDICTION, ""),
        "report_found": False,
        "error": None,
        "evaluation_error": EVALUATION_ERRORS.get(iid),
    }
    rp = log_dir / LOG_REPORT
    test_output = log_dir / "test_output.txt"
    setup_failed = a.source == "SWE-bench_Verified" and test_output.is_file() and (
        official_test_setup_failed(test_output.read_text(errors="replace"))
    )
    if setup_failed:
        entry["evaluation_error"] = "official_test_setup_failed"
        entry["error"] = "Canonical test setup did not reach the test runner"
    elif rp.exists():
        rep = json.loads(rp.read_text())[iid]
        entry.update({
            "report_found": True,
            "resolved": rep.get("resolved"),
            "patch_exists": rep.get("patch_exists"),
            "patch_successfully_applied": rep.get("patch_successfully_applied"),
            "tests_status": rep.get("tests_status"),
        })
        ts = rep.get("tests_status", {})
        entry["f2p_success"] = ts.get("FAIL_TO_PASS", {}).get("success", [])
        entry["f2p_failure"] = ts.get("FAIL_TO_PASS", {}).get("failure", [])
        entry["p2p_success"] = ts.get("PASS_TO_PASS", {}).get("success", [])
        entry["p2p_failure"] = ts.get("PASS_TO_PASS", {}).get("failure", [])
    else:
        logf = log_dir / "run_instance.log"
        if logf.exists():
            txt = logf.read_text(errors="replace")
            m = re.search(r"Timeout error|Failed to apply patch|Error", txt)
            entry["error"] = (m.group(0) if m else "no report.json") + " (see run_instance.log)"
        else:
            entry["error"] = "no run_instance.log (container/image failure?)"
    # test runtime as reported by the harness
    logf = log_dir / "run_instance.log"
    if logf.exists():
        m = re.search(r"Test runtime: ([\d_,.]+) seconds", logf.read_text(errors="replace"))
        if m:
            entry["test_runtime_sec"] = float(m.group(1).replace("_", "").replace(",", ""))
    entry["expected_f2p"] = spec.FAIL_TO_PASS
    entry["expected_p2p"] = spec.PASS_TO_PASS
    entry['eval_script_sha256'] = hashlib.sha256(spec.eval_script.encode()).hexdigest()
    out["instances"].append(entry)

n = len(out["instances"])
out["summary"] = {
    "n_instances": n,
    "n_report": sum(1 for e in out["instances"] if e["report_found"]),
    "n_resolved": sum(1 for e in out["instances"] if e.get("resolved")),
    "unresolved": [e["instance_id"] for e in out["instances"] if e["report_found"] and not e.get("resolved")],
    "failed_to_run": [e["instance_id"] for e in out["instances"] if not e["report_found"]],
}
Path(a.out).write_text(json.dumps(out, indent=2))
print(f"[driver] wrote {a.out}: {json.dumps(out['summary'])}")
