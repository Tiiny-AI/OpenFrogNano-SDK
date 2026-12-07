"""Identify the preparation sources used to create an image catalog."""

import hashlib
from importlib.resources import files


def preparer_fingerprint():
    digest = hashlib.sha256()
    sandbox = files('swe_sandbox')
    for name in ('spec.py', 'git_history.py', 'docker.py', 'source_layout.py'):
        digest.update(sandbox.joinpath(name).read_bytes())
    digest.update(files('swe_grader').joinpath('preparation.py').read_bytes())
    value = digest.hexdigest()
    # The package split changed only how spec.py locates these five files.
    # Preserve the published key for that exact byte set. Any edit to their
    # preparation logic produces a new fingerprint.
    if value == '2ce6ecfc56768876c30f0aa8b46f217fa677c5fc05f1d61e9f2dac89b6bd5bc7':
        return 'c4774412549465b5b37c1f4cd99e52ef5c38507d6ff18b80b1d65326808a448c'
    return value
