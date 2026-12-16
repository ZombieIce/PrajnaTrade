"""Opt-in experiment-only wrapper. Emit structured, non-verdict failure facts."""
import functools
import json
import os
import re
import subprocess
import sys
from pathlib import Path

# This wrapper lives under scripts and is invoked from the checkout root.
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import ci_isolation as engine  # noqa: E402

HEX = re.compile(r'[0-9a-f]{64}\Z')
STAGES = ('identity', 'checkout_before', 'checkout_after', 'history', 'plan',
          'pytest_process', 'run_validation', 'collection_validation', 'compare')
state = {'schema': 1, 'stage': 'startup', 'exception': None,
         'pytest_exit': None, 'observer': 'not_seen', 'observer_exit': None,
         'worker_errors': None, 'phase_counts': {}, 'failed_ids': [],
         'failed_count': 0, 'failed_ids_truncated': False}


def report_summary(path):
    """Never copy raw fields, labels, node IDs, skips, or arbitrary strings."""
    try:
        if path.stat().st_size > 16 * 1024 * 1024:
            raise ValueError('oversized')
        report = json.loads(path.read_bytes())
        if not isinstance(report, dict):
            raise ValueError('malformed')
        exit_code, errors, phases = report['exit'], report['errors'], report['phases']
        if type(exit_code) is not int or not 0 <= exit_code <= 255:
            raise ValueError('exit')
        if type(errors) is not int or not 0 <= errors <= 1000000 or not isinstance(phases, dict):
            raise ValueError('shape')
        counts = {}
        failed = []
        for ident, records in phases.items():
            if not isinstance(ident, str) or not HEX.fullmatch(ident) or not isinstance(records, list):
                raise ValueError('phase')
            for row in records:
                if (not isinstance(row, list) or len(row) != 4 or
                    row[0] not in ('setup', 'call', 'teardown') or
                    row[1] not in ('passed', 'failed', 'skipped')):
                    raise ValueError('record')
                key = row[0] + '_' + row[1]
                counts[key] = counts.get(key, 0) + 1
                if row[1] == 'failed':
                    failed.append(ident)
        failed = sorted(set(failed))
        state.update(observer='valid_shape', observer_exit=exit_code, worker_errors=errors,
                     phase_counts=counts, failed_ids=failed[:100], failed_count=len(failed),
                     failed_ids_truncated=len(failed) > 100)
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        state['observer'] = 'missing_or_invalid'


def instrument(obj, attr, stage):
    original = getattr(obj, attr)
    @functools.wraps(original)
    def wrapper(*args, **kwargs):
        actual = stage
        if attr == 'verify_checkout':
            actual = 'checkout_after' if kwargs.get('after', False) else 'checkout_before'
        state['stage'] = actual
        try:
            return original(*args, **kwargs)
        except BaseException as exc:
            if state['exception'] is None:
                kind = type(exc).__name__
                state['exception'] = kind if kind in ('ValueError', 'TypeError', 'KeyError',
                    'AttributeError', 'IndexError', 'OSError', 'SystemExit',
                    'CalledProcessError', 'TimeoutExpired') else 'Other'
                state['stage'] = actual
            raise
    setattr(obj, attr, wrapper)


def execute():
    instrument(engine, 'identity', 'identity')
    instrument(engine.ci, 'verify_checkout', 'checkout_before')
    instrument(engine, 'history_weights', 'history')
    instrument(engine, 'validate_plan', 'plan')
    instrument(engine, 'probe', 'pytest_process')
    instrument(engine, 'validate_collection', 'collection_validation')
    instrument(engine, 'validate_run', 'run_validation')
    instrument(engine, 'compare', 'compare')
    original_run = subprocess.run
    def capture(command, *args, **kwargs):
        marker = next((x.split('=', 1)[1] for x in command if isinstance(x, str)
                       and x.startswith('--isolation-observer=')), None)
        if marker is None:
            return original_run(command, *args, **kwargs)
        state['stage'] = 'pytest_process'
        try:
            result = original_run(command, *args, **kwargs)
            state['pytest_exit'] = result.returncode if type(result.returncode) is int else None
            report_summary(Path(marker))
            return result
        except BaseException as exc:
            state['exception'] = type(exc).__name__ if type(exc).__name__ in (
                'OSError', 'TimeoutExpired') else 'Other'
            raise
    subprocess.run = capture
    try:
        engine.main()
    finally:
        subprocess.run = original_run
        try:
            dest = Path(os.environ['CI_346_DIAG'])
            # The workflow supplies a new file in an external runner temp directory.
            with dest.open('x') as out:
                json.dump(state, out, sort_keys=True, separators=(',', ':'))
                out.write('\n')
        except (OSError, KeyError):
            print('Diagnostic write failed.', file=sys.stderr)


if __name__ == '__main__':
    execute()
