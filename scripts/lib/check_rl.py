"""Validate the SDK's RL inputs and query configured services without submitting work."""

import importlib.util
import json
import os
from pathlib import Path
import sys
from urllib.request import ProxyHandler, Request, build_opener


def required(key):
    value = os.environ.get(key)
    if not value:
        raise ValueError(f"set {key}")
    return value


def task_rows(path, sources):
    rows = []
    with Path(path).open(encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            row = json.loads(line)
            task = row.get("task")
            if not isinstance(row.get("prompt"), str) or not isinstance(task, dict):
                raise ValueError(f"{path}, row {number}: expected prompt and task")
            if not task.get("task_id") or task.get("source") not in sources:
                raise ValueError(f"{path}, row {number}: unexpected task identity or source")
            rows.append(row)
    if not rows:
        raise ValueError(f"{path} is empty")
    return rows


def service(url, path, fields):
    request = Request(url.rstrip("/") + path, headers={"X-Request-ID": "sdk-preflight"})
    with build_opener(ProxyHandler({})).open(request, timeout=8) as response:
        payload = json.load(response)
    if any(payload.get(key) != value for key, value in fields.items()):
        raise ValueError(f"unexpected response from {path}, expected {fields}")


def main():
    errors = []

    def check(label, operation):
        try:
            value = operation()
            print(f"OK    {label}")
            return value
        except Exception as exc:
            print(f"FAIL  {label}: {exc}", file=sys.stderr)
            errors.append(label)

    def runtime():
        modules = ("molt", "ray", "torch", "vllm", "vllm_router", "nemo_automodel", "swe_sandbox", "swe_grader")
        missing = [name for name in modules if importlib.util.find_spec(name) is None]
        if missing:
            raise ValueError("install " + ", ".join(missing))

    def checkpoint():
        model = required("MODEL_PATH")
        if model.startswith(("/", ".")) and not (Path(model) / "config.json").is_file():
            raise ValueError(f"missing config.json in {model}")

    def synthetic():
        from swe_grader.datasets import load_grading, load_rows
        root = Path(required("SYNTHESISED_TASKS_ROOT"))
        registered = load_rows(root)
        for row in rows:
            task = row["task"]
            if task.get("source") is None:
                key = task["task_id"]
                if registered.get(key) != {"task": task, "prompt": row["prompt"]}:
                    raise ValueError(f"solver row differs from registered dataset for {key}")
                load_grading(root, key)

    check("training Python packages discoverable", runtime)
    check("starting checkpoint setting", checkpoint)
    rows = check("training solver JSONL", lambda: task_rows(required("TRAIN_DATASET"), {None, "SWE-rebench"})) or []
    capabilities = {"tool_timeout_override": True}
    if os.getenv("SWE_SANDBOX_ROLLOUT_POLICY") == "frognano-rl":
        capabilities.update(pip_index_host="pypi.tuna.tsinghua.edu.cn", pip_extra_index_disabled=True)
    check("training Hermes capabilities", lambda: service(required("HERMES_TRAIN_SERVER_URL"),
                                                          "/v1/rollout_capabilities", capabilities))
    sources = {r["task"].get("source") for r in rows}
    if None in sources:
        check("synthetic task bindings and grading files", synthetic)
        check("synthetic grader health", lambda: service(required("SYNTHESISED_GRADER_URL"), "/healthz", {"status": "ok"}))
    if "SWE-rebench" in sources:
        check("SWE-rebench scorer health", lambda: service(os.getenv("SWE_TRAIN_REWARD_SERVER_URL")
              or required("SWE_REWARD_SERVER_URL"), "/health", {"ok": True}))
    want_eval = os.getenv("EVAL_EXECUTION", "async") != "off"
    if want_eval:
        check("Verified solver JSONL", lambda: task_rows(required("EVAL_DATASET"), {"SWE-bench_Verified"}))
        check("Verified Hermes health", lambda: service(required("HERMES_EVAL_SERVER_URL"), "/health", {"ok": True}))
        check("Verified scorer health", lambda: service(required("SWE_REWARD_SERVER_URL"), "/health", {"ok": True}))
    for kind, module in (("TRAIN", "offline_train"), ("EVAL", "offline_eval")):
        catalog = os.getenv(f"SWE_SANDBOX_{kind}_CATALOG")
        if catalog and (kind == "TRAIN" or want_eval):
            def catalog_check():
                from importlib import import_module
                required(f"SWE_SANDBOX_{kind}_TARGET")
                loader = import_module("swe_sandbox." + module)
                if not loader.load_catalog(Path(catalog)):
                    raise ValueError(f"catalog missing: {catalog}")
            check(f"{kind.lower()} catalog and Docker target setting", catalog_check)
    if errors:
        return 1
    print("Driver input checks passed. Worker connectivity, image inventory, GPU allocation and model loading require deployment.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
