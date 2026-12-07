"""One CPU-only SWE episode against a locally prepared fixture and pinned harness."""
import asyncio
from contextlib import contextmanager
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from urllib.request import urlopen
from uuid import uuid4

import pytest

SDK = Path(__file__).resolve().parents[1]


@contextmanager
def serving(server):
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_prepared_training_episode(tmp_path, monkeypatch):
    if not os.getenv("SDK_SMOKE_DATASET"):
        pytest.skip("set SDK_SMOKE_DATASET and SDK_SMOKE_CATALOG for a local Docker fixture")
    from openfrognano_swe_harness import harness_root
    from molt.agents import ChatContext
    from swe_grader.executor import DockerExecutor
    from swe_grader.resources import ResourceLoader
    from swe_grader.service import JobManager, Server
    from swe_sandbox.offline_train import load_catalog

    source = Path(os.environ["SDK_SMOKE_DATASET"])
    catalog = Path(os.environ["SDK_SMOKE_CATALOG"]).resolve()
    harness = Path(os.environ.get("SDK_SMOKE_HARNESS") or harness_root()).resolve(strict=True)
    load_catalog(catalog)
    row = json.loads((source / "train.jsonl").read_text().splitlines()[0])
    task_id = row["task"]["task_id"]
    dataset = tmp_path / "dataset"
    dataset.mkdir()
    (dataset / "train.jsonl").write_text(json.dumps(row) + "\n")
    shutil.copytree(source / "grading" / task_id, dataset / "grading" / task_id)
    artifacts = tmp_path / "rollouts"
    artifacts.mkdir()
    home = tmp_path / "hermes"
    home.mkdir()
    shutil.copyfile(SDK / "components/OpenFrogNano-Hermes/configs/rollout.yaml", home / "config.yaml")
    for key in ("SDK_CONFIG", "SWE_SANDBOX_WORKFLOW", "SWE_SANDBOX_ROLLOUT_POLICY", "MOLT_WEAVE_ENABLE"):
        monkeypatch.delenv(key, raising=False)
    for key, value in {
        "SYNTHESISED_TASKS_ROOT": str(dataset), "SYNTHESISED_DATASET": "sdkfixture",
        "SWE_ROLLOUT_ARTIFACT_ROOT": str(artifacts), "SWE_SANDBOX_TRAIN_TARGET": "local",
        "SWE_SANDBOX_TRAIN_CATALOG": str(catalog), "HERMES_TRAJECTORY_SERVER_TOKEN": secrets.token_hex(16),
        "HERMES_HOME": str(home),
    }.items():
        monkeypatch.setenv(key, value)

    marker = uuid4().hex
    messages = []
    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            messages.append(request["messages"][-1]["content"])
            text = "<final>Verified.</final>"
            if len(messages) == 1:
                command = f"echo {marker} > sdk_smoke_marker.txt; cat sdk_smoke_marker.txt"
                text = f"<tool_call><function=terminal><parameter=command>{command}</parameter></function></tool_call>"
            payload = dict(id="fixture", model="fixture", created=0, object="chat.completion",
                           choices=[dict(index=0, message=dict(role="assistant", content=text), finish_reason="stop")],
                           usage=dict(prompt_tokens=10, completion_tokens=10, total_tokens=20))
            body = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    path = SDK / "components/OpenFrogNano-RL/molt/agents/hermes_swe_rebench.py"
    spec = importlib.util.spec_from_file_location("sdk_swe_agent", path)
    agent = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(agent)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    hermes_url = f"http://127.0.0.1:{port}"
    monkeypatch.setenv("HERMES_TRAIN_SERVER_URL", hermes_url)
    executor = DockerExecutor(tmp_path / "grades", tmp_path / "work", harness, container_network="none")
    # This test owns a new namespace and has no orphan jobs. A host-wide sweep
    # would touch other services on development machines with shared Docker.
    monkeypatch.setattr(executor, "orphan_job_ids", lambda: [])
    loader = ResourceLoader([], datasets={"sdkfixture": str(dataset)}, patch_roots=[str(artifacts)])
    manager = JobManager(loader, executor, workers=1)
    try:
        with serving(Server(("127.0.0.1", 0), manager, submit_pool=2, query_pool=2)) as grader, serving(ThreadingHTTPServer(("127.0.0.1", 0), Model)) as model:
            monkeypatch.setenv("SYNTHESISED_GRADER_URL", grader)
            env = {**os.environ, "HERMES_HOST": "127.0.0.1", "HERMES_PORT": str(port),
                   "PYTHON": os.environ.get("SDK_SMOKE_HERMES_PYTHON", sys.executable)}
            with (tmp_path / "hermes.log").open("w") as log:
                proc = subprocess.Popen([SDK / "scripts/start_train_hermes.sh"], env=env, stdout=log, stderr=log)
                try:
                    for _ in range(150):
                        if proc.poll() is not None:
                            pytest.fail((tmp_path / "hermes.log").read_text()[-2000:])
                        try:
                            with urlopen(hermes_url + "/health", timeout=1) as res:
                                if json.load(res)["ok"]:
                                    break
                        except OSError:
                            time.sleep(.2)
                    else:
                        pytest.fail("Hermes did not start")
                    check_env = {**os.environ, "TRAIN_DATASET": str(dataset / "train.jsonl"),
                                 "EVAL_DATASET": "", "EVAL_EXECUTION": "off", "MODEL_PATH": "fixture/model", "PYTHON": sys.executable}
                    subprocess.run([SDK / "scripts/run_rl.sh", "0", "--check"], env=check_env, check=True)
                    context = ChatContext(messages=[{"role":"user","content":row["prompt"]}], tools=None,
                        prompt=row["prompt"], label=row["task"], images=None, base_url=model+"/v1",
                        session_url=model, model_name="fixture", api_key="fixture", session_id=uuid4().hex,
                        sampling_params=SimpleNamespace(max_tokens=128,temperature=0,top_p=1), max_length=65536, max_turns=3)
                    result = asyncio.run(agent.SWERebenchAgent().run(context))
                finally:
                    proc.terminate()
                    proc.wait(timeout=20)
    finally:
        manager.close()
    folder, = artifacts.glob("rollout-*")
    assert result.info["hermes/end_reason"] == "natural_finish", result.info
    assert len(messages) == 2 and marker in messages[1]
    export = (folder / "patch.diff").read_bytes()
    assert marker.encode() in export and sha256(export).hexdigest() == result.info["swe/patch_sha256"]
    assert json.loads((folder / "prepared_environment.json").read_text())["mode"] == "offline_train"
    grade = json.loads((folder / "grade.json").read_text())
    assert grade["job"]["state"] == "completed" and grade["job"]["report"]["patch_sha256"] == sha256(export).hexdigest()
    assert result.score == float(grade["job"]["report"]["success"])
