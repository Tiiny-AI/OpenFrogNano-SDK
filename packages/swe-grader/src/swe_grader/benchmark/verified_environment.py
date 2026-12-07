"""Prepare the pinned SWE-bench Verified test suite for isolated scoring."""

import re
import shlex


TEST_SETUP_FAILED = ">>>>> Verified test setup failed"
START = ": '>>>>> Start Test Output'"
TEST_PATCH = re.compile(
    r"(?ms)^(?P<checkout>git checkout [^\n]+)\n"
    r"git apply -v - <<'(?P<delimiter>[A-Za-z0-9_]+)'\n"
    r"(?P<patch>.*?)^(?P=delimiter)$"
)
DIFF_HEADER = re.compile(r"(?m)^diff --git (.+)$")
DIFF_PATHS = re.compile(r"a/([\w./@+\[\]-]+) b/([\w./@+\[\]-]+)", re.ASCII)
PYTEST_OPTIONS = "-rA -v --color=no"
THREAD_ENV = {
    "OPENBLAS_NUM_THREADS": "1",
    "OMP_NUM_THREADS": "1",
    "MKL_NUM_THREADS": "1",
    "NUMEXPR_NUM_THREADS": "1",
    "NUMBA_NUM_THREADS": "1",
    "LOKY_MAX_CPU_COUNT": "4",
}


RESTORE = """verified_restore_test_paths() {
    local base=$1 path
    shift
    for path in "$@"; do
        if git cat-file -e "$base:$path" 2>/dev/null; then
            git checkout "$base" -- ":(literal)$path" || return 1
        else
            if [[ -d "$path" && ! -L "$path" ]]; then
                return 1
            fi
            if git ls-files --error-unmatch -- ":(literal)$path" >/dev/null 2>&1; then
                git rm -f -- ":(literal)$path" || return 1
            else
                git clean -fx -- ":(literal)$path" || return 1
            fi
        fi
    done
}
"""


def scoring_resources(instance_id):
    if instance_id.startswith("pydata__xarray-"):
        return "24g", dict(THREAD_ENV)
    if instance_id.startswith("scikit-learn__scikit-learn-"):
        return "8g", dict(THREAD_ENV)
    return "8g", {}


def adapt_verified_script(row):
    """Protect canonical test paths and request named pytest results."""
    script = row["eval_script"]
    changes = list(TEST_PATCH.finditer(script))
    if len(changes) != 1:
        raise ValueError("Expected one frozen Verified test patch")
    change = changes[0]
    base_commit = row["base_commit"]
    checkout = shlex.split(change["checkout"])
    if not re.fullmatch(r"[0-9a-f]{40}", base_commit) or checkout[2] != base_commit:
        raise ValueError("Verified test checkout must use the pinned BASE")

    paths = set()
    for header in DIFF_HEADER.findall(change["patch"]):
        match = DIFF_PATHS.fullmatch(header)
        if not match:
            raise ValueError("Unsupported Verified test patch path")
        paths.update(match.groups())
    if not paths or any(set(path.split("/")) & {"", ".", "..", ".git"} for path in paths):
        raise ValueError("Invalid Verified test patch paths")
    if not set(checkout[3:]) <= paths:
        raise ValueError("Verified test checkout paths differ from its embedded patch")

    restore = shlex.join(["verified_restore_test_paths", base_commit, *sorted(paths)])
    failure = f"printf '%s\\n' {shlex.quote(TEST_SETUP_FAILED)} >&2; exit 86"
    patch = (
        RESTORE + f"\n{restore} || {{ {failure}; }}\n"
        f"if ! git apply -v - <<'{change['delimiter']}'\n"
        f"{change['patch']}{change['delimiter']}\n"
        f"then\n    {failure}\nfi"
    )
    tail = script[change.end():]
    if tail.count(change["checkout"]) != 1:
        raise ValueError("Expected one Verified test cleanup checkout")
    tail = tail.replace(change["checkout"], restore)
    if row["repo"] in {"sphinx-doc/sphinx", "pydata/xarray"}:
        if row["repo"] == "sphinx-doc/sphinx":
            tail, count = re.subn(
                r"(?m)^(tox [^\n]+? -- )", rf"\g<1>{PYTEST_OPTIONS} ", tail
            )
        else:
            tail, count = re.subn(
                r"(?m)^((?:pytest|python -m pytest) [^\n]+)$",
                rf"\g<1> {PYTEST_OPTIONS}", tail,
            )
        if count != 1:
            raise ValueError("Expected one pytest invocation in Verified test output")

    return script[:change.start()] + patch + tail


def official_test_setup_failed(output):
    setup = output.split(START, 1)[0]
    return TEST_SETUP_FAILED in setup.splitlines()
