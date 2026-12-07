"""Use frozen Verified evaluation scripts with the existing SWE-bench harness."""
from dataclasses import dataclass, fields

from swebench.harness.constants import FAIL_ONLY_REPOS
from swebench.harness.log_parsers import MAP_REPO_TO_PARSER
from swebench.harness.log_parsers import python as parsers
from swebench.harness.test_spec.test_spec import TestSpec, make_test_spec


@dataclass
class VerifiedTestSpec(TestSpec):
    official_eval_script: str = ''

    @property
    def eval_script(self) -> str:
        return self.official_eval_script


def make_verified_spec(row: dict, **kwargs) -> VerifiedTestSpec:
    """Validate the frozen contract without changing test or grading semantics."""
    if row.get('eval_type') != 'pass_and_fail' or row['repo'] in FAIL_ONLY_REPOS:
        raise ValueError('Unsupported Verified eval_type')
    parser_name = row.get('log_parser', '')
    if not parser_name.startswith('parse_log_'):
        raise ValueError('Unsupported Verified log_parser')
    parser = getattr(parsers, parser_name, None)
    if parser is None or parser is not MAP_REPO_TO_PARSER.get(row['repo']):
        raise ValueError('Verified log_parser differs from the harness repo parser')
    for key in ('FAIL_TO_PASS', 'PASS_TO_PASS'):
        tests = row.get(key)
        if not isinstance(tests, list) or not all(isinstance(t, str) and t for t in tests):
            raise ValueError(f'{key} must be a list of test identifiers')
        if len(tests) != len(set(tests)):
            raise ValueError(f'{key} contains duplicate tests')
    if not row['FAIL_TO_PASS']:
        raise ValueError('Verified FAIL_TO_PASS must not be empty')
    script = row.get('eval_script')
    if not isinstance(script, str) or not script.startswith('#!/bin/bash\n'):
        raise ValueError('Missing or unsupported Verified eval_script')
    spec = make_test_spec(row, **kwargs)
    return VerifiedTestSpec(**{f.name: getattr(spec, f.name) for f in fields(TestSpec)},
                            official_eval_script=script)
