"""Node-local scoring service; official harness runs in one subprocess per patch."""
from __future__ import annotations
import argparse
import base64
import hashlib
import json
import os
import signal
from pathlib import Path
import subprocess
import sys
import time
import uuid
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .verified_environment import scoring_resources

FIELDS = ['instance_id', 'repo', 'version', 'base_commit', 'problem_statement',
          'hints_text', 'test_patch', 'FAIL_TO_PASS', 'PASS_TO_PASS',
          'install_config', 'docker_image', 'environment_setup_commit',
          'image', 'eval_script', 'log_parser', 'eval_type']
MAX_PATCH = 8 * 1024 * 1024


def run_harness(cmd, work, output, timeout):
    """Bound the whole harness process tree, including setup and Docker waits."""
    if timeout <= 0:
        raise TimeoutError('scoring deadline expired before harness start')
    proc = subprocess.Popen(cmd, cwd=work, stdout=output, stderr=subprocess.STDOUT,
                            start_new_session=True)
    try:
        return proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait(timeout=5)
        raise TimeoutError('scoring deadline exceeded; harness process group stopped') from exc


class RewardHTTPServer(ThreadingHTTPServer):
    # Absorb connection bursts without imposing a scoring concurrency limit.
    request_queue_size = 512


def classify(entry, log):
    """Map official outcomes; never turn an unexplained missing report into zero."""
    if entry.get('evaluation_error') == 'official_test_setup_failed':
        return {'status': 'infra_error', 'reward': None, 'reason': 'official_test_setup_failed',
                'error': 'Canonical test suite could not be restored or applied; see test_output.txt'}
    if entry.get('report_found') and isinstance(entry.get('resolved'), bool):
        return {'status': 'ok', 'reward': float(entry['resolved']), 'reason': 'resolved' if entry['resolved'] else 'tests_failed'}
    # Recorded from the harness exception, never inferred from model/test output.
    if entry.get('evaluation_error') == 'patch_apply_failed':
        return {'status': 'ok', 'reward': 0.0, 'reason': 'patch_apply_failed'}
    # A timeout needs diagnosis: host starvation and policy hangs are different.
    # Do not guess a zero from the harness's shared EvaluationError type.
    return {'status': 'infra_error', 'reward': None, 'reason': 'evaluation_incomplete',
            'error': entry.get('error') or 'No valid official report; inspect logs (timeouts require diagnosis)'}


def cleanup_harness_container(client, name, image_ref, *, deadline=None):
    """Confirm this scoring invocation's container is gone; retain its image."""
    from docker.errors import NotFound
    deadline = deadline if deadline is not None else time.monotonic() + 120

    def bound(limit):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError('Scoring container cleanup deadline exceeded')
        # Each score owns its SDK client; changing its timeout cannot affect
        # concurrent requests. Reserve time for verification after removal.
        client.api.timeout = min(limit, remaining)

    bound(10)
    try:
        container = client.containers.get(name)
    except NotFound:
        return
    if container.attrs.get('Config', {}).get('Image') != image_ref:
        raise RuntimeError('Scoring container image differs from the pinned request')
    removal_error = None
    bound(60)
    try:
        container.remove(force=True)
    except Exception as exc:
        # A removal that timed out can still have completed on the daemon.
        removal_error = exc
    bound(10)
    try:
        client.containers.get(name)
    except NotFound:
        return
    raise RuntimeError('Scoring container cleanup could not be confirmed' +
                       (': ' + str(removal_error) if removal_error is not None else ''))


class Scorer:
    def __init__(self, args):
        import docker
        self.args = args
        from .swe_task_data import load_manifest
        self.manifest = load_manifest(Path(args.manifest))
        self.rows = {iid: record['official'] for iid, record in self.manifest.items()}
        self.eligible = set(Path(args.eligible_ids).read_text().splitlines())
        if not self.eligible <= self.rows.keys():
            raise ValueError('Eligible IDs missing from authoritative dataset')
        self.docker = docker.from_env()
        self.root = Path(args.output_root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.workers = threading.BoundedSemaphore(getattr(args, 'workers', 64))
        (self.root / 'service-config.json').write_text(json.dumps(vars(args), indent=2))

    def score(self, request):
        received = time.monotonic()
        client_deadline = request.get('score_deadline_unix')
        # Convert the caller's wall clock once; all local phase timing is monotonic.
        client_end = received + (float(client_deadline) - time.time() if client_deadline is not None else 600)
        cleanup_budget = getattr(self.args, 'cleanup_timeout', 120)
        response_budget = getattr(self.args, 'response_margin', 60)
        queue_budget = getattr(self.args, 'queue_timeout', 60)
        run_id = 'swe-' + uuid.uuid4().hex
        work = self.root / run_id
        work.mkdir(mode=0o2775)
        result = {'status': 'infra_error', 'reward': None, 'run_id': run_id,
                  'artifact_dir': str(work), 'instance_id': request.get('instance_id'),
                  'rollout_id': request.get('rollout_id'), 'patch_sha256': request.get('patch_sha256')}
        container_name = None
        execution_image = None
        client = None
        acquired = False
        execution_started = None
        try:
            remaining = min(received + queue_budget, client_end - response_budget) - time.monotonic()
            acquired = self.workers.acquire(timeout=max(0, remaining)) if remaining > 0 else False
            if not acquired:
                raise TimeoutError('scoring deadline expired while waiting for a scoring worker')
            execution_started = time.monotonic()
            deadline = min(execution_started + getattr(self.args, 'score_timeout', 360),
                           client_end - cleanup_budget - response_budget)
            if deadline <= execution_started:
                raise TimeoutError('scoring deadline expired before harness start')
            iid = request['instance_id']
            if iid not in self.eligible:
                raise ValueError('task has not passed base/gold environment admission checks')
            row = self.rows[iid]
            if request['base_commit'] != row['base_commit']:
                raise ValueError('base_commit differs from authoritative dataset')
            source = self.manifest[iid]['source']
            expected = self.manifest[iid]['image_ref']
            if request['image_ref'] != expected:
                raise ValueError('image digest differs from frozen copy records')
            execution_image = expected
            if source == 'SWE-rebench' or os.environ.get('SWE_SANDBOX_WORKFLOW') or (source == 'SWE-bench_Verified' and os.environ.get('SWE_SANDBOX_EVAL_CATALOG')):
                from swe_sandbox.benchmark import prepared_benchmark_environment
                prepared = prepared_benchmark_environment(expected, row['base_commit'], evaluation=source == 'SWE-bench_Verified')
                if prepared is not None:
                    execution_image = prepared[0]['image_id']
                    result['prepared_environment'] = dict(key=prepared[0]['key'], source_image_ref=expected,
                                                           execution_image_id=execution_image)
                else:
                    result['prepared_environment'] = dict(mode='original', fallback_reason='training_image_not_prepared')
            patch = base64.b64decode(request['patch_base64'], validate=True)
            if len(patch) > MAX_PATCH or hashlib.sha256(patch).hexdigest() != request['patch_sha256']:
                raise ValueError('patch size/hash mismatch')
            patch_text = patch.decode('utf-8')
            (work / 'patch.diff').write_bytes(patch)
            (work / 'request.json').write_text(json.dumps({k: v for k, v in request.items() if k != 'patch_base64'}, indent=2))
            import docker
            client = docker.from_env(timeout=max(.001, min(10, deadline - time.monotonic())))
            if not (source == 'SWE-bench_Verified' and os.environ.get('SWE_SANDBOX_EVAL_IMAGE_RECEIPT')):
                client.images.get(execution_image)  # Legacy path only.
            data = {k: row[k] for k in FIELDS if k in row}
            memory = '8g'
            if source == 'SWE-bench_Verified':
                memory, _ = scoring_resources(iid)
            (work / 'dataset.jsonl').write_text(json.dumps(data) + '\n')
            (work / 'predictions.jsonl').write_text(json.dumps({'instance_id': iid,
                'model_name_or_path': 'baseline1', 'model_patch': patch_text}) + '\n')
            (work / 'ids.txt').write_text(iid + '\n')
            cmd = [sys.executable, '-m', 'swe_grader.benchmark.driver',
                   '--fork', self.args.fork, '--dataset-jsonl', str(work / 'dataset.jsonl'),
                   '--predictions', str(work / 'predictions.jsonl'), '--instance-ids', str(work / 'ids.txt'),
                   '--run-id', run_id, '--namespace', '192.168.16.3:5000/swerebench',
                   '--instance-image-tag', 'baseline1-20260921', '--max-workers', '1',
                   '--timeout', str(min(self.args.test_timeout, max(1, int(deadline-time.monotonic())))),
                   '--cpus', '4', '--memory', memory, '--defer-cleanup',
                   '--out', str(work / 'harness-result.json')]
            cmd += ['--source', source, '--image-ref', expected]
            # Fixed harness TestSpec naming, including this invocation's UUID.
            container_name = f'sweb.eval.{iid.lower()}.{run_id}'
            with (work / 'console.log').open('w') as out:
                code = run_harness(cmd, work, out, deadline - time.monotonic())
            if code:
                raise RuntimeError(f'harness process exit {code}; see console.log')
            summary = json.loads((work / 'harness-result.json').read_text())
            entries = summary['instances']
            if len(entries) != 1 or entries[0]['instance_id'] != iid:
                raise ValueError('harness report identity/count mismatch')
            log_dir = work / 'logs/run_evaluation' / run_id / 'baseline1' / iid
            log = (log_dir / 'run_instance.log').read_text(errors='replace') if (log_dir / 'run_instance.log').exists() else ''
            result.update(classify(entries[0], log))
            result['report'] = {k: v for k, v in entries[0].items() if k != 'gold_patch'}
            result['official_report_path'] = str(log_dir / 'report.json')
        except Exception as exc:
            result.update(status='infra_error', reward=None, reason='scoring_error', error=str(exc))
        finally:
            business_end = time.monotonic()
            result['grading_result'] = {key: result.get(key) for key in ('status', 'reward', 'reason', 'error')}
            cleanup_deadline = min(business_end + cleanup_budget, client_end - response_budget)
            if container_name is not None:
                try:
                    cleanup_harness_container(client, container_name, execution_image, deadline=cleanup_deadline)
                except Exception as exc:
                    result.update(status='infra_error', reward=None, reason='container_cleanup_error',
                                  cleanup_error=str(exc))
            try:
                if client is not None:
                    client.close()
            except Exception as exc:
                result['client_close_error'] = str(exc)
            finally:
                if acquired:
                    self.workers.release()
            result['timings'] = dict(queue_seconds=(execution_started or business_end)-received,
                execution_seconds=business_end-execution_started if execution_started is not None else 0,
                cleanup_seconds=time.monotonic()-business_end,
                budgets=dict(client=max(0,client_end-received),queue=queue_budget,execution=getattr(self.args,'score_timeout',360),
                             test=self.args.test_timeout,cleanup=cleanup_budget,response_margin=response_budget))
        (work / 'result.json').write_text(json.dumps(result, indent=2))
        return result


class Handler(BaseHTTPRequestHandler):
    def send_json(self, status, data):
        blob = json.dumps(data).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(blob)))
        self.end_headers()
        self.wfile.write(blob)

    def do_GET(self):
        self.send_json(200 if self.path == '/health' else 404,
                       {'ok': self.path == '/health', 'service': 'swe-reward'})

    def do_POST(self):
        if self.path != '/score':
            return self.send_json(404, {'error': 'not found'})
        size = int(self.headers.get('Content-Length', 0))
        if not 0 < size <= MAX_PATCH * 2:
            return self.send_json(413, {'error': 'invalid request size'})
        try:
            request = json.loads(self.rfile.read(size))
            result = self.server.scorer.score(request)
        except Exception as exc:
            return self.send_json(400, {'status': 'infra_error', 'error': str(exc)})
        self.send_json(200, result)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--host', default='127.0.0.1')
    ap.add_argument('--port', type=int, default=8766)
    ap.add_argument('--manifest', required=True)
    ap.add_argument('--fork', help='Override the installed OpenFrogNano harness with a source directory')
    ap.add_argument('--test-timeout', type=int, default=300)
    ap.add_argument('--score-timeout', type=int, default=360, help='Business execution only, excluding queue and cleanup')
    ap.add_argument('--queue-timeout', type=int, default=60)
    ap.add_argument('--cleanup-timeout', type=int, default=120)
    ap.add_argument('--response-margin', type=int, default=60)
    ap.add_argument('--workers', type=int, default=64)
    ap.add_argument('--eligible-ids', required=True)
    ap.add_argument('--output-root', required=True)
    args = ap.parse_args()
    if args.fork is None:
        from openfrognano_swe_harness import harness_root
        args.fork = str(harness_root())
    else:
        args.fork = str(Path(args.fork).resolve())
    if min(args.test_timeout,args.score_timeout,args.queue_timeout,args.cleanup_timeout,args.response_margin,args.workers) <= 0:
        ap.error('Timeouts, margin and workers must be positive')
    if args.test_timeout > args.score_timeout:
        ap.error('--test-timeout must fit --score-timeout')
    os.umask(0o002)
    server = RewardHTTPServer((args.host, args.port), Handler)
    server.scorer = Scorer(args)
    print(f'SWE reward server listening on {args.host}:{args.port}', flush=True)
    server.serve_forever()


if __name__ == '__main__':
    main()
