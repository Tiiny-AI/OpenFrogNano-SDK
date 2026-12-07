"""Verify the packaged harness in a checkout or installed environment."""
import hashlib
import json

from openfrognano_swe_harness import harness_root


def test_grader_harness_sources_match_manifest():
    root = harness_root()
    manifest = root / "openfrognano_swe_harness" / "SOURCE_MANIFEST.json"
    hashes = json.loads(manifest.read_text())["sha256"]
    assert {"swebench/harness/docker_utils.py", "swebench/harness/log_parsers/python.py",
            "swebench/harness/run_evaluation.py"} <= hashes.keys()
    for relative, expected in hashes.items():
        if relative.startswith("swebench/"):
            assert hashlib.sha256((root / relative).read_bytes()).hexdigest() == expected, relative
