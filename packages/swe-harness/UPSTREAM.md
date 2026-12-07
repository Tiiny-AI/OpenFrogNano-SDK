# SWE execution harness

OpenFrogNano maintains this SDK package. Its benchmark implementation comes from the MIT-licensed SWE-rebench fork. [Upstream commit 980d0cca8aa4e73f1d9f894e906370bef8c4de8a](https://github.com/SWE-rebench/SWE-bench-fork/tree/980d0cca8aa4e73f1d9f894e906370bef8c4de8a) · [License](LICENSE)

All 149 paths and SHA256 digests in the historical pre-migration snapshot manifest matched that upstream commit. The SDK copy preserves the current shared runtime. The SDK supplies its own distribution metadata and package README. The original README is preserved in `docs/README.upstream.md`. The historical modification to the evaluation code is in `swebench/harness/run_evaluation.py`. Its `run_instances` opens the Docker client with a 300-second API timeout and accepts an optional `prechecked_images` set. When supplied, the function validates that the references occur in the test specs and uses them in place of a daemon-wide image listing. With no set supplied it retains the original listing path. The benchmark driver uses this parameter; the in-container test timeout remains a separate argument.

`openfrognano_swe_harness/SOURCE_MANIFEST.json` records the shipped file hashes and the original hash for modified files. The TaskPilot grader consumes its `sha256` mapping. An SDK-local ignore exception keeps the upstream `tests/test_data/pvlib.jsonl` fixture visible to Git. To check all payload files from the SDK root on Linux:

```bash
(cd packages/swe-harness && python3 -c 'import json; m=json.load(open("openfrognano_swe_harness/SOURCE_MANIFEST.json")); print("\n".join(f"{h}  {p}" for p,h in m["sha256"].items()))' | sha256sum --check --quiet)
```
