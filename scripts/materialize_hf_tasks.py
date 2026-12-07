#!/usr/bin/env python3
"""Convert one official Tiiny/OpenFrogNano-Tasks Parquet split into an SDK solver/grader bundle."""
import argparse
import json
import os
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory

SDK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SDK / 'packages/swe-grader/src'))
from swe_grader.datasets import TASK_KEYS, load_grading, load_rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('parquet', type=Path)
    parser.add_argument('--image-lock', required=True, type=Path, help='Docker tag to digest-pinned linux/amd64 reference JSON')
    parser.add_argument('--output', required=True, type=Path, help='New dataset directory')
    args = parser.parse_args()
    import pyarrow.parquet as pq

    refs = json.loads(args.image_lock.read_text())
    root = args.output.resolve()
    root.parent.mkdir(parents=True, exist_ok=True)
    if root.exists():
        parser.error(f'Output already exists: {root}')
    with TemporaryDirectory(dir=root.parent) as staging:
        stage = Path(staging) / 'dataset'
        stage.mkdir()
        with (stage / 'train.jsonl').open('w', encoding='utf-8') as solver:
            for batch in pq.ParquetFile(args.parquet).iter_batches():
                for row in batch.to_pylist():
                    task = {k: row[k] for k in sorted(TASK_KEYS)}
                    key = task['task_id']
                    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', key):
                        raise ValueError('Invalid task ID')
                    tag = task['docker_image']
                    pinned = refs[tag]
                    if not re.fullmatch(re.escape(tag.rsplit(':',1)[0]) + r'@sha256:[0-9a-f]{64}', pinned):
                        raise ValueError(f'Image lock does not pin the source repository for {tag}')
                    task['docker_image'] = pinned
                    solver.write(json.dumps({'prompt': row['prompt'], 'task': task}, ensure_ascii=False) + '\n')
                    grading = {k: row[k] for k in ('f2p_tests', 'p2p_tests', 'result_parser',
                               'authored_tests', 'hidden_test_files') if row.get(k) is not None}
                    grading['commands'] = {k: row[k + '_command'] for k in ('f2p','p2p')}
                    folder = stage / 'grading' / key
                    folder.mkdir(parents=True)
                    (folder / 'grading.json').write_text(json.dumps(grading, ensure_ascii=False) + '\n')
                    (folder / 'hidden-tests.patch').write_bytes(row['hidden_tests_patch'].encode('utf-8'))
        tasks = load_rows(stage)
        for key in tasks:
            load_grading(stage, key)
        os.rename(stage, root)
    print(f'{len(tasks)} task and grading records validated in {root}')


if __name__ == '__main__':
    main()
