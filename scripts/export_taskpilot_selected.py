#!/usr/bin/env python3
"""Export selected TaskPilot revisions to a minimal, mergeable RL dataset.

From the SDK workspace:
  python3 scripts/export_taskpilot_selected.py runs/taskpilot/round1-a01/selected --output datasets/round1

Only train.jsonl and grading/<task_id>/{grading.json,hidden-tests.patch}
are written. This script never executes initialization or test commands.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import hashlib
from functools import partial
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import sys
import tempfile


TASK_KEYS = {
    "task_id", "environment_id",
    "base_commit", "docker_image", "cwd", "docker_init_command",
}
GRADING_KEYS = {"f2p_tests", "p2p_tests", "commands", "result_parser"}
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def text(value):
    return isinstance(value, str) and bool(value.strip()) and "\0" not in value


def positive(value):
    return type(value) is int and value > 0


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f"JSON 重复字段：{key}")
        result[key] = value
    return result


def parse_json(raw):
    def reject(value):
        raise ValueError(f"JSON 非有限数值：{value}")
    return json.loads(raw, object_pairs_hook=unique_object, parse_constant=reject)


def read_json(path):
    return parse_json(path.read_text(encoding="utf-8"))


def encoded(value, *, pretty=False):
    return (json.dumps(value, ensure_ascii=False, allow_nan=False,
                       indent=2 if pretty else None,
                       separators=None if pretty else (",", ":")) + "\n").encode("utf-8")


def source_file(root, relative):
    require(text(relative), "资源引用缺少路径")
    path = PurePosixPath(relative)
    require(not path.is_absolute() and "\\" not in relative
            and all(part not in {"", ".", ".."} for part in relative.split("/")),
            f"资源必须使用包内相对路径：{relative}")
    resolved = (root / relative).resolve(strict=True)
    require(resolved.is_relative_to(root) and resolved.is_file(),
            f"资源引用越过 bundle 边界：{relative}")
    return resolved


def check_command(command):
    require(text(command), "初始化或测试命令为空")
    # These commands run inside containers. Refuse explicit host dependencies;
    # arbitrary dynamically constructed shell paths cannot be proved statically.
    require(not re.search(r"/mnt/|/home/zsh/|(?:^|[\s'\"=])(?:\.\.?/)*runs/taskpilot/", command),
            "命令仍含宿主机/run 路径；请先将依赖内嵌到容器命令中")


def validate_row(row):
    require(type(row) is dict and set(row) == {"prompt", "task"}, "训练行必须仅含 prompt/task")
    require(text(row["prompt"]), "题面为空")
    task = row["task"]
    require(type(task) is dict and set(task) == TASK_KEYS, "task 字段不符合精简格式")
    for key in ("task_id", "environment_id"):
        require(isinstance(task[key], str) and IDENTIFIER.fullmatch(task[key]), f"非法 {key}")
    require(isinstance(task["base_commit"], str)
            and re.fullmatch(r"[0-9a-f]{40}", task["base_commit"]), "base_commit 必须固定到 commit")
    require(isinstance(task["docker_image"], str)
            and re.fullmatch(r"[^\s@]+@sha256:[0-9a-f]{64}", task["docker_image"]),
            "docker_image 必须固定到 digest")
    cwd = task["cwd"]
    require(text(cwd) and cwd.startswith("/") and str(PurePosixPath(cwd)) == cwd
            and ".." not in PurePosixPath(cwd).parts and "\\" not in cwd, "cwd 必须为规范绝对路径")
    check_command(task["docker_init_command"])


def validate_grading(grading):
    require(type(grading) is dict and GRADING_KEYS <= set(grading) <= GRADING_KEYS | {'authored_tests', 'hidden_test_files'}, "grading 字段不符合精简格式")
    for key in ("f2p_tests", "p2p_tests"):
        tests = grading[key]
        require(type(tests) is list and tests and all(text(t) for t in tests), f"{key} 必须为非空测试列表")
        require(len(set(tests)) == len(tests), f"{key} 含重复测试")
    require(not set(grading["f2p_tests"]) & set(grading["p2p_tests"]), "F2P/P2P 测试重叠")
    require(type(grading["commands"]) is dict and set(grading["commands"]) == {"f2p", "p2p"},
            "缺少 F2P/P2P 命令")
    for command in grading["commands"].values():
        check_command(command)
    require(grading["result_parser"] in {"pytest-junit-v1", "pytest-harness-v1"}, "不支持的结果解析器")
    if 'authored_tests' in grading:
        authored = grading['authored_tests']
        require(type(authored) is list and authored and all(text(t) and '::' in t for t in authored)
                and len(set(authored)) == len(authored), '无效的完整隐藏测试清单')
        require(grading['result_parser'] == 'pytest-junit-v1'
                and set(authored) <= set(grading['f2p_tests'] + grading['p2p_tests'])
                and set(grading['f2p_tests']) <= set(authored), '隐藏测试未完整纳入评分')
    if 'hidden_test_files' in grading:
        require('authored_tests' in grading and type(grading['hidden_test_files']) is list
                and grading['hidden_test_files'] and all(text(p) for p in grading['hidden_test_files'])
                and len(set(grading['hidden_test_files'])) == len(grading['hidden_test_files'])
                and set(grading['hidden_test_files']) == {t.split('::')[0] for t in grading['authored_tests']},
                '完整隐藏测试尚未验证分类或文件清单不一致')


@dataclass
class Task:
    row: dict
    grading: dict
    patch: bytes

    @property
    def identity(self):
        return self.row["task"]["task_id"]

    @property
    def directory(self):
        return Path("grading") / self.identity


def load_manual_admissions(path):
    """Explicit operator exceptions; never rewrite a calibration result."""
    if path is None:
        return {}
    manifest = read_json(Path(path))
    require(manifest.get('schema_version') == 1
            and manifest.get('approved_by') == 'user'
            and text(manifest.get('reason')), '人工录取清单缺少明确授权和原因')
    records = manifest.get('records')
    require(isinstance(records, list) and records, '人工录取清单为空')
    result = {}
    for record in records:
        source = Path(record['selected_ref']['path'])
        require(source.is_absolute(), '人工录取引用必须为绝对路径')
        source = source.resolve(strict=True)
        require(source not in result, '人工录取清单含重复 selected')
        result[source] = record
    return result


def check_manual_admission(path, index, task_path, summary_path, summary, record):
    require((record['task_id'], record['revision']) == (index['task_id'], index['revision']),
            '人工录取任务身份不匹配')
    for source, expected in ((path, record['selected_ref']['sha256']),
                             (task_path, record['task_sha256']),
                             (summary_path, record['summary_sha256'])):
        require(hashlib.sha256(source.read_bytes()).hexdigest() == expected,
                f'人工录取来源 SHA 不匹配：{source}')
    require(summary['admission'] == 'refinement_required'
            and summary['successes'] == record['successes']
            and summary.get('final_successes') == record['final_successes'],
            '人工录取原始校准结果不匹配')


def load_selected(path, *, manual_admissions=None):
    index = read_json(path)
    root = Path(index["bundle_root"])
    require(root.is_absolute(), "bundle_root 必须为绝对路径")
    root = root.resolve(strict=True)
    task_file = source_file(root, index["task_path"])
    task = read_json(task_file)
    identity = task["task_id"], task["revision"]
    require(positive(identity[1]), "源任务 revision 必须为正整数")
    require(identity == (index["task_id"], index["revision"]), "selected 与任务身份不一致")
    summary_path = Path(index["summary_ref"]["path"]).resolve(strict=True)
    require(summary_path.is_relative_to(root), "校准摘要不在任务包内")
    summary = read_json(summary_path)
    require((summary["task_id"], summary["task_revision"]) == identity, "校准摘要任务身份不一致")
    require(positive(summary["N"]) and summary["valid_attempts"] == summary["N"],
            "任务未完成有效校准")
    manual = (manual_admissions or {}).get(path.resolve())
    if manual is not None:
        check_manual_admission(path, index, task_file, summary_path, summary, manual)
    else:
        require(summary["admission"] == "admitted", "任务未录取；人工例外需要显式清单")
    env_ref = task["environment_ref"]
    env = read_json(source_file(root, env_ref["path"]))
    env_identity = env["environment_id"], env["revision"]
    require(env_identity == (env_ref["environment_id"], env_ref["revision"]), "环境身份不一致")
    grading_ref = task["grading_ref"]
    source_grading = read_json(source_file(root, grading_ref["path"]))
    require((source_grading["resource_id"], source_grading["revision"])
            == (grading_ref["resource_id"], grading_ref["revision"]), "评分资源身份不一致")
    require((source_grading["task_id"], source_grading["task_revision"]) == identity
            and (source_grading["environment_id"], source_grading["environment_revision"]) == env_identity,
            "评分任务/环境身份不一致")
    require(source_grading["result_parser"] == env["test_runner"]["result_parser"], "评分/环境解析器不一致")
    require(source_grading["result_policy"] == {"skip": "reject", "xfail": "reject", "zero_tests": "error"},
            "评分策略与精简格式的固定行为不一致")
    command = "set -e\ncd -- " + shlex.quote(env["cwd"])
    for step in env["initialization"]:
        require(step["shell"] == "bash", "仅支持 Bash 初始化步骤")
        check_command(step["command"])
        command += "\n" + step["command"] + "\n"
    row = dict(prompt=task["problem_statement"], task=dict(
        task_id=identity[0], environment_id=env_identity[0], base_commit=env["base_commit"],
        docker_image=env["image_ref"], cwd=env["cwd"], docker_init_command="bash -lc " + shlex.quote(command)))
    grading = {key: source_grading[key] for key in sorted(GRADING_KEYS)}
    for key in ('authored_tests', 'hidden_test_files'):
        if key in source_grading:
            grading[key] = source_grading[key]
    validate_row(row)
    validate_grading(grading)
    patch = source_file(root, source_grading["hidden_test_patch"]["path"]).read_bytes()
    if manual is not None:
        for source, expected in ((source_file(root, env_ref['path']), manual['environment_sha256']),
                                 (source_file(root, grading_ref['path']), manual['grading_sha256'])):
            require(hashlib.sha256(source.read_bytes()).hexdigest() == expected,
                    f'人工录取资源 SHA 不匹配：{source}')
        require(hashlib.sha256(patch).hexdigest() == manual['hidden_tests_sha256'],
                '人工录取隐藏测试 SHA 不匹配')
    return Task(row, grading, patch)


def output_path(root, relative):
    path = root / relative
    for candidate in (path, *path.parents):
        if candidate == root:
            break
        require(not candidate.is_symlink(), f"数据集内不能使用软链接：{candidate}")
    return path


def load_materials(root, row):
    validate_row(row)
    directory = output_path(root, Path("grading") / row["task"]["task_id"])
    require({p.name for p in directory.iterdir()} == {"grading.json", "hidden-tests.patch"},
            f"评分目录缺文件或含额外文件：{directory}")
    grading = read_json(output_path(root, directory.relative_to(root) / "grading.json"))
    validate_grading(grading)
    patch = output_path(root, directory.relative_to(root) / "hidden-tests.patch").read_bytes()
    return Task(row, grading, patch)


def add_task(tasks, item):
    task_id = item.identity
    if task_id in tasks:
        old = tasks[task_id]
        require(old == item, f"任务内容冲突：{task_id}")
        return False
    tasks[task_id] = item
    return True


def parallel(pool, function, items):
    """Return input-ordered results; drain work before a caller removes staging."""
    futures = []
    try:
        for item in items:
            futures.append(pool.submit(function, item))
        return [future.result() for future in futures]
    finally:
        # In particular, a failed writer must not leave other threads writing
        # into TemporaryDirectory while its context manager cleans it up.
        wait(futures)


def needs_materials(root, item):
    directory = output_path(root, item.directory)
    if not directory.exists():
        return True
    # A previous interruption may have committed materials but not train.
    require(load_materials(root, item.row) == item, f"已有评分材料冲突：{directory}")
    return False


def plan_export(root, incoming, *, pool=None):
    if pool is None:
        with ThreadPoolExecutor(max_workers=16) as executor:
            return plan_export(root, incoming, pool=executor)
    tasks = {}
    if root.exists():
        require(root.is_dir(), f"输出不是目录：{root}")
        require({p.name for p in root.iterdir()} <= {"train.jsonl", "grading"}, "输出目录含非精简数据集文件")
        train = output_path(root, Path("train.jsonl"))
        if train.exists():
            rows = []
            for number, line in enumerate(train.read_text(encoding="utf-8").splitlines(), 1):
                require(bool(line.strip()), f"train.jsonl 第 {number} 行为空")
                rows.append(parse_json(line))
            for item in parallel(pool, partial(load_materials, root), rows):
                require(item.identity not in tasks, f"train.jsonl 重复任务：{item.identity}")
                add_task(tasks, item)
    skipped, new = 0, []
    for item in incoming:
        if not add_task(tasks, item):
            skipped += 1
            continue
        new.append(item)
    needed = parallel(pool, partial(needs_materials, root), new)
    materials = [item for item, missing in zip(new, needed) if missing]
    return list(tasks.values()), materials, dict(added=len(new), skipped=skipped, total=len(tasks))


@contextmanager
def dataset_lock(root, dry_run):
    if not root.exists() and dry_run:
        yield
        return
    root.mkdir(parents=True, exist_ok=True)
    # Lock the directory inode, so the dataset needs no persistent lock file.
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("另一个发布进程正在写入此目录") from exc
        yield
    finally:
        os.close(fd)


def selected_files(source):
    source = Path(source).resolve(strict=True)
    files = sorted(source.glob("*.json")) if source.is_dir() else [source]
    require(bool(files), f"没有 selected JSON：{source}")
    return files


def read_selected(path, *, manual_admissions=None):
    try:
        return load_selected(path, manual_admissions=manual_admissions)
    except (ValueError, KeyError, TypeError, OSError) as exc:
        raise ValueError(f"读取 {path} 失败：{exc}") from exc


def stage_materials(stage, item):
    directory = stage / item.directory
    directory.mkdir(parents=True)
    (directory / "grading.json").write_bytes(encoded(item.grading, pretty=True))
    (directory / "hidden-tests.patch").write_bytes(item.patch)


def export_selected(selected, output, *, dry_run=False, workers=16, manual_admissions=None):
    require(positive(workers), "workers 必须为正整数")
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="taskpilot-export") as pool:
        groups = parallel(pool, selected_files, selected)
        paths = [path for group in groups for path in group]
        manual = load_manual_admissions(manual_admissions)
        require(set(manual) <= {path.resolve() for path in paths},
                '人工录取清单含未在本次输入中的任务')
        incoming = parallel(pool, partial(read_selected, manual_admissions=manual), paths)
        root = Path(output).resolve()
        with dataset_lock(root, dry_run):
            tasks, materials, stats = plan_export(root, incoming, pool=pool)
            if dry_run or not stats["added"]:
                return stats
            # Same filesystem as output; no temporary files remain in the dataset.
            with tempfile.TemporaryDirectory(prefix=f".{root.name}-export-", dir=root.parent) as temporary:
                stage = Path(temporary)
                parallel(pool, partial(stage_materials, stage), materials)
                staged_train = stage / "train.jsonl"
                with staged_train.open("wb") as stream:
                    for item in tasks:
                        stream.write(encoded(item.row))
                    stream.flush()
                    os.fsync(stream.fileno())
                if materials:
                    (root / "grading").mkdir(exist_ok=True)
                for item in materials:
                    (stage / item.directory).rename(root / item.directory)
                # Readers see the old or the new complete row list, never half a row.
                os.replace(staged_train, root / "train.jsonl")
            return stats


def main(argv=None):
    parser = argparse.ArgumentParser(description="将 TaskPilot selected 导出/追加到独立精简数据集（仅标准库，不执行命令）")
    parser.add_argument("selected", nargs="+", type=Path, help="一个或多个 selected 目录，或具体 selected JSON")
    parser.add_argument("--output", required=True, type=Path, help="目标 checkpoint 数据集目录")
    parser.add_argument("--dry-run", action="store_true", help="检查源数据、已有数据和冲突，不创建或修改数据集")
    parser.add_argument("--workers", type=int, default=16, help="并行读取/准备文件的线程数（默认 16，1 为串行）")
    parser.add_argument("--manual-admissions", type=Path,
                        help="显式用户人工录取清单；逐题绑定 selected/题面/原校准/评分资源 SHA，原摘要不变")
    args = parser.parse_args(argv)
    if args.workers < 1:
        parser.error("--workers 必须为正整数")
    try:
        stats = export_selected(args.selected, args.output, dry_run=args.dry_run, workers=args.workers,
                                manual_admissions=args.manual_admissions)
    except (ValueError, KeyError, TypeError, OSError) as exc:
        parser.exit(1, f"导出失败：{exc}\n")
    prefix = "检查通过，预计" if args.dry_run else "导出完成，"
    print(f"{prefix}新增 {stats['added']} 条，跳过 {stats['skipped']} 条重复数据；总计 {stats['total']} 条。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
