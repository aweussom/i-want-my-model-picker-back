"""Copied from ../cloud-and-local-coding-harness (05d29b5); run-subset.ps1 calls it the same way bench-harbor.ps1 does there.

Reduce one Harbor job directory to one JSON line per trial, without host addresses.

Why: Harbor's job directory holds full trajectories and the job config with the Ollama URLs, so it stays out of
git (results/harbor/ is ignored). What the comparison between seats needs is small: did the hidden tests pass, how
long did the agent work, how many tokens, and did the main agent delegate at all.

    python harbor-summary.py --job results/harbor/r1-local-5090 --seat local-5090 --out results/harbor-r1-local-5090.jsonl

In: a job directory written by `harbor run`, the seat name. Out: the JSONL file (replaced), and one summary line
on stdout.
"""
import argparse
import json
import pathlib
from datetime import datetime


def phase_seconds(phase):
    """Seconds between a Harbor phase's started_at and finished_at.

    Why: Harbor reports each phase (environment setup, agent setup, agent execution, verifier) as two ISO
    timestamps; the seats are compared on agent execution only, since setup installs OpenCode and says nothing
    about the model.
    In: the phase dict from a trial's result.json, or None when the phase never ran.
    Out: seconds as float, or None.
    """
    if not phase or not phase.get('started_at') or not phase.get('finished_at'):
        return None
    start = datetime.fromisoformat(phase['started_at'])
    end = datetime.fromisoformat(phase['finished_at'])
    return round((end - start).total_seconds(), 1)


def count_tool_calls(trial_dir):
    """Count tool calls in a trial's trajectory, and how many of them delegate to a subagent.

    Why: a hybrid seat only tests the local subagent if the main model calls OpenCode's `task` tool; a seat that
    never delegates measured the cloud model alone and must be read that way.
    In: the trial directory. Out: (all tool calls, `task` calls); (None, None) when there is no trajectory, which
    is recorded as missing rather than as zero.
    """
    path = trial_dir / 'agent' / 'trajectory.json'
    if not path.exists():
        return None, None
    trajectory = json.loads(path.read_text(encoding='utf-8'))
    names = [call.get('function_name') for step in trajectory.get('steps', []) for call in (step.get('tool_calls') or [])]
    return len(names), sum(1 for name in names if name == 'task')


def summarize_trial(trial_dir, seat):
    """One trial's result.json as a flat row.

    Why: one row per trial keeps attempts apart, so pass@1 and its spread can be computed later without rereading
    the job directory.
    In: the trial directory, the seat name. Out: the row dict; reward is None when the verifier gave none (agent
    crashed or timed out before it), and `exception` then names why.
    """
    result = json.loads((trial_dir / 'result.json').read_text(encoding='utf-8'))
    agent = result.get('agent_result') or {}
    verifier = result.get('verifier_result') or {}
    exception = result.get('exception_info') or {}
    tool_calls, task_calls = count_tool_calls(trial_dir)
    return {
        'seat': seat,
        'task': result.get('task_name'),
        'trial': result.get('trial_name'),
        'reward': (verifier.get('rewards') or {}).get('reward'),
        'exception': exception.get('exception_type'),
        'agent_s': phase_seconds(result.get('agent_execution')),
        'setup_s': phase_seconds(result.get('agent_setup')),
        'input_tokens': agent.get('n_input_tokens'),
        'cached_tokens': agent.get('n_cache_tokens'),
        'output_tokens': agent.get('n_output_tokens'),
        'tool_calls': tool_calls,
        'task_calls': task_calls,
        'started_at': result.get('started_at'),
    }


def main():
    """Parse arguments, write the JSONL, print passed/total and the summed agent seconds.

    Why a printed line: bench-harbor.ps1 copies it into bench.log, which is what gets read in the morning.
    In: command line (--job, --seat, --out). Out: exit code 0; 1 when the job directory holds no trial results.
    """
    parser = argparse.ArgumentParser()
    parser.add_argument('--job', required=True)
    parser.add_argument('--seat', required=True)
    parser.add_argument('--out', required=True)
    args = parser.parse_args()

    job_dir = pathlib.Path(args.job)
    trial_dirs = sorted(p.parent for p in job_dir.glob('*/result.json'))
    if not trial_dirs:
        print(f'no trial results under {job_dir}')
        return 1
    rows = [summarize_trial(trial_dir, args.seat) for trial_dir in trial_dirs]
    with open(args.out, 'w', encoding='utf-8') as handle:
        for row in rows:
            handle.write(json.dumps(row) + '\n')

    passed = sum(1 for row in rows if row['reward'] == 1.0)
    errored = sum(1 for row in rows if row['exception'])
    seconds = sum(row['agent_s'] or 0 for row in rows)
    delegating = sum(1 for row in rows if row['task_calls'])
    print(f'{args.seat}: {passed}/{len(rows)} passed, {errored} with an exception, agent time {seconds:.0f} s, '
          f'{delegating} trials delegated  ->  {args.out}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
