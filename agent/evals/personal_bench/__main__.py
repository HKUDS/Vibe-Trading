"""Build, run and replay trusted local benchmark examples."""

import argparse
import importlib.metadata
import json
import platform
from pathlib import Path

from .environment import Environment
from .respondents import decide
from .tasks import VERSION, build, canonical, digest, load, read_pack, require, save
from .verifier import grade


def _manual(history):
    print(json.dumps(history, ensure_ascii=False))
    return json.loads(input("Action JSON > "))


def _run_case(item, mode, record=None):
    env = item["environment"]
    prefix = []
    results = {}
    for branch in sorted(env["variants"]):
        world = env["variants"][branch]
        actions = []
        shared = env["fork"] == "prefix" and branch != "B"

        def act(history):
            nonlocal shared
            key = canonical(history)
            i = len(actions)
            # Once diverged, no decisions cross branches, even after restart.
            shared = shared and i < len(prefix) and prefix[i][0] == key
            if record is not None:
                saved = record["branches"][branch]["actions"]
                require(len(actions) < len(saved), "Truncated action script")
                command = saved[len(actions)]
            elif shared:
                command = prefix[i][1]
            else:
                command = _manual(history) if mode == "manual" else decide(history, mode)
            if shared:
                require(canonical(prefix[i][1]) == canonical(command), "Shared decision changed")
            if branch == "B" and env["fork"] == "prefix":
                prefix.append((key, command))
            actions.append(command)
            return command

        host = Environment(item["task"], world, env["first_due"])
        evidence = host.run(act)
        verdict = grade(item, branch, evidence)
        results[branch] = {"actions": actions, "evidence": evidence, "verdict": verdict}
    states = [r["verdict"]["status"] for r in results.values()]
    lower = states.count("pass") / len(states)
    upper = 1 - states.count("fail") / len(states)
    return {
        "root_id": item["root_id"],
        "family": item["family_id"],
        "branches": results,
        "score_bounds": [lower, upper],
    }


def _show(case):
    for key, r in case["branches"].items():
        v = r["verdict"]
        states = " ".join(f"{phase}={x['status']}" for phase, x in v["phases"].items())
        errors = [
            code for x in v["phases"].values() for code in x["problems"] + [c["code"] for c in x["checks"] if c["code"]]
        ]
        print(case["family"], key, states, ", ".join(errors))
    print(case["root_id"], "score bounds", case["score_bounds"])


def _write_run(pack, mode, target):
    cases = [_run_case(item, mode) for item in pack["body"]["cases"]]
    meta = {
        "version": VERSION,
        "python": platform.python_version(),
        "jsonschema": importlib.metadata.version("jsonschema"),
        "source": {p.name: digest(p.read_text(encoding="utf8")) for p in Path(__file__).parent.glob("*.py")},
        "pack": pack["fingerprint"],
        "respondent": mode,
        "repeat": 1,
    }
    save(target, {"run_id": digest([meta, cases]), "manifest": meta, "cases": cases})
    for case in cases:
        _show(case)


def _replay(pack, path):
    run = load(path)
    require(run["manifest"]["pack"] == pack["fingerprint"], "Wrong task pack")
    require(digest([run["manifest"], run["cases"]]) == run["run_id"], "Audit file changed")
    for item, record in zip(pack["body"]["cases"], run["cases"], strict=True):
        actual = _run_case(item, None, record)
        require(canonical(actual) == canonical(record), f"Replay mismatch: {item['root_id']}")
        print("MATCH", actual["root_id"], "actions, observations, state and checks")


def main():
    """Run a local dev-pack command. No remote adapters are loaded."""
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="cmd", required=True)
    for name in ("build", "run", "replay"):
        parser = sub.add_parser(name)
        parser.add_argument("source", type=Path, help="Protocol directory for build, pack for run/replay")
        parser.add_argument("file", type=Path, help="Pack or run artifact")
        if name == "run":
            parser.add_argument("--mode", choices=["reference", "faulty", "skip-cancel", "manual"], default="reference")
    args = cli.parse_args()
    if args.cmd == "build":
        build(args.source, args.file)
        print("Built", args.file)
    elif args.cmd == "run":
        _write_run(read_pack(args.source), args.mode, args.file)
    else:
        _replay(read_pack(args.source), args.file)


if __name__ == "__main__":
    main()
