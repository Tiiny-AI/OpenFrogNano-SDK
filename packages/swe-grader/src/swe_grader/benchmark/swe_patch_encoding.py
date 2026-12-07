"""UTF-8 display adapter for the fixed harness's read-only Git diff logging."""
from contextlib import contextmanager


@contextmanager
def utf8_git_diff_logs(container_class):
    """Keep non-UTF-8 log bytes from aborting an otherwise valid evaluation.

    This exact command is used only for before/after diagnostic diffs in the
    fixed harness. Never alter patch transfer, apply results or test output.
    """
    original = container_class.exec_run

    def exec_run(self, command, *args, **kwargs):
        result = original(self, command, *args, **kwargs)
        if command == 'git -c core.fileMode=false diff' and isinstance(result.output, bytes):
            output = result.output.decode('utf-8', errors='backslashreplace').encode('utf-8')
            return result._replace(output=output)
        return result

    container_class.exec_run = exec_run
    try:
        yield
    finally:
        container_class.exec_run = original


@contextmanager
def deferred_container_cleanup(evaluation, expected):
    """Let the scorer clean its one owned container under a separate deadline."""
    if expected is None:
        yield []
        return
    original = evaluation.cleanup_container
    deferred = []

    def cleanup(client, container, logger):
        if container is None:
            return
        if container.name not in expected:
            raise RuntimeError('Refusing to defer an unrelated scoring container')
        deferred.append(container.name)

    evaluation.cleanup_container = cleanup
    try:
        yield deferred
    finally:
        evaluation.cleanup_container = original
