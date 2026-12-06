"""Exercise the actual shell recipes and Molt argument validation without Ray submission."""
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import pytest

SDK = Path(__file__).resolve().parents[2]
RL = SDK / "components/OpenFrogNano-RL"


@pytest.mark.parametrize("round_num,length,turns,steps,cp", [(0, 65536, 75, 100, 2), (1, 65536, 75, 200, 2),
                                                            (2, 98304, 150, 70, 4)])
def test_round(tmp_path, round_num, length, turns, steps, cp):
    from molt.cli import train_rl_ray
    assert Path(train_rl_ray.__file__).resolve().is_relative_to(RL)
    capture = tmp_path / "capture.py"
    capture.write_text(f"#!{sys.executable}\nimport json,os,sys\nprint(json.dumps([sys.argv[1:], os.environ['HERMES_TRAJECTORY_MAX_TURNS']]))\n")
    capture.chmod(0o755)
    env = {**os.environ, "PYTHON": str(capture), "MODEL_PATH": "fixture", "TRAIN_DATASET": "train.jsonl",
           "EVAL_DATASET": "eval.jsonl"}
    env.pop("HERMES_TRAJECTORY_MAX_TURNS", None)
    cmd = RL / f"examples/openfrognano/run_round{round_num}.sh"
    argv, actual_turns = json.loads(subprocess.check_output([cmd], cwd=RL, env=env))
    assert argv[:3] == ["-u", "-m", "molt.cli.train_rl_ray"] and int(actual_turns) == turns
    def validated(args):
        assert (args.data.max_len, args.train.max_steps, args.fsdp.cp_size) == (length, steps, cp)
        assert (args.data.input_key, args.data.label_key) == ("prompt", "task")
        assert args.data.apply_chat_template and args.eval.max_turns == 150
    with patch.object(sys, "argv", ["train_rl_ray", *argv[3:]]):
        train_rl_ray.main(train_fn=validated)
