"""Frozen SWE task manifests and solver-only input, shared by preparation/scoring."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import shlex

from swe_grader.preparation import build_initialization

SOURCES = {'SWE-rebench': 'docker_image', 'SWE-bench_Verified': 'image'}
INIT = {
    'SWE-rebench': '. /opt/conda/etc/profile.d/conda.sh && conda activate testbed',
    'SWE-bench_Verified': (
        '. /opt/miniconda3/etc/profile.d/conda.sh && conda activate testbed && '
        '(git -C /testbed show-ref --verify --quiet refs/frognano/image-base || '
        'git -C /testbed update-ref refs/frognano/image-base HEAD)'
    ),
}
# Embed the same self-contained exporter used by RL prepared containers.
# Prefer the selected grader package in frozen services; standalone data tools
# can load the adjacent workspace source without an editable installation.
from swe_grader.patches import export_template

EXPORT = export_template(exclude_issue=True, stage_all=True)



def validate_record(record: dict) -> None:
    source = record.get('source')
    if source not in SOURCES:
        raise ValueError(f'Unsupported SWE source: {source}')
    row = record['official']
    iid = record.get('instance_id', '')
    if not re.fullmatch(r'[A-Za-z0-9_.-]+', iid) or iid != row['instance_id']:
        raise ValueError('Invalid/mismatched instance_id')
    if not re.fullmatch(r'[0-9a-f]{40}', row.get('base_commit', '')):
        raise ValueError('Invalid base_commit')
    ref = record.get('image_ref', '')
    if not re.fullmatch(r'[^@\s]+@sha256:[0-9a-f]{64}', ref):
        raise ValueError('Expected an immutable image reference')
    prefix = 'swebench/' if source == 'SWE-bench_Verified' else 'swerebench/'
    original = row.get(SOURCES[source], '')
    if not original.startswith(prefix):
        raise ValueError('Image source namespace mismatch')
    image_repo = original.split('@', 1)[0]
    if ':' in image_repo.rsplit('/', 1)[-1]:
        image_repo = image_repo.rsplit(':', 1)[0]
    repository = ref.split('@', 1)[0]
    if repository != image_repo and repository.partition('/')[2] != image_repo:
        raise ValueError('Mirror image repository does not match official source')
    if not record.get('docker_init_command'):
        raise ValueError('Missing frozen environment initialization')


def load_manifest(path: Path) -> dict[str, dict]:
    data = json.loads(path.read_text())
    if data.get('schema_version') != 1:
        raise ValueError('Unsupported SWE manifest schema')
    records = {}
    for record in data['tasks']:
        validate_record(record)
        iid = record['instance_id']
        if iid in records:
            raise ValueError(f'Duplicate task: {iid}')
        records[iid] = record
    if not records:
        raise ValueError('Empty SWE manifest')
    return records


def build_records(rows: list[dict], source: str, copy_directory: Path) -> list[dict]:
    """Only admit completed mirror copies, with agreeing source/target digests."""
    if source not in SOURCES:
        raise ValueError(f'Unsupported SWE source: {source}')
    copies = {}
    for path in sorted(copy_directory.glob('*.json')):
        item = json.loads(path.read_text())
        if item.get('status') != 'complete':
            continue
        ref, digest = item['target_ref'], item['source_digest']
        if not ref.endswith('@' + digest) or item.get('target_digest', digest) != digest:
            raise ValueError(f'Mirror digest mismatch: {path}')
        key = item['source_ref']
        if key in copies and copies[key] != ref:
            raise ValueError(f'Conflicting mirror records: {key}')
        copies[key] = ref
    records = []
    seen = set()
    for row in rows:
        iid = row['instance_id']
        if iid in seen:
            raise ValueError(f'Duplicate task: {iid}')
        seen.add(iid)
        ref = copies.get(row[SOURCES[source]])
        if ref is None:
            continue
        initialization = (build_initialization(row.get('install_config'), INIT[source])
                          if source == 'SWE-rebench' else INIT[source])
        record = {'instance_id': iid, 'source': source, 'image_ref': ref,
                  'docker_init_command': initialization, 'official': row}
        validate_record(record)
        records.append(record)
    return records


def solver_row(record: dict) -> dict:
    validate_record(record)
    row = record['official']
    init = record['docker_init_command']
    export_base = 'refs/frognano/image-base' if record['source'] == 'SWE-bench_Verified' else row['base_commit']
    task = {
        'task_id': record['instance_id'], 'source': record['source'],
        'base_commit': row['base_commit'], 'docker_init_command': init,
        'environment_id': record['instance_id'], 'docker_image': record['image_ref'],
        'cwd': '/testbed', 'preserve_image_home': True,
        'container_cpu': 4, 'container_memory': 8192, 'verify_on_max_turns': True,
        'prompt': row['problem_statement'],
        'patch_export': {'command': 'cd /testbed && ' + INIT[record['source']] + ' && python -c ' +
                         shlex.quote(EXPORT.format(base=export_base))},
    }
    return {'prompt': row['problem_statement'], 'task': task}


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()
