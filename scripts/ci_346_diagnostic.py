"""Opt-in experiment-only wrapper. Emit structured, non-verdict failure facts."""
import copy
import functools
import json
import os
import re
import subprocess
import stat
import sys
from pathlib import Path

# This wrapper lives under scripts and is invoked from the checkout root.
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import ci_isolation as engine  # noqa: E402

HEX = re.compile(r'[0-9a-f]{64}\Z')
IDENTITY_FIELDS = frozenset({
    'scope', 'tested', 'tree', 'platform', 'machine', 'kernel_sha256', 'cpu_count',
    'mac_build', 'install_profile', 'python', 'python_build_sha256', 'packages',
    'workflow_files', 'workflow', 'runner_os', 'runner_arch', 'image', 'image_os',
    'command', 'instrumentation',
})
state = {'schema': 2, 'identity_comparison': 'not_compared', 'identity_mismatch_fields': [], 'stage': 'startup', 'exception': None,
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


def identity_diff(current, planned):
    """Report only names explicitly allowed here; never persist compared values."""
    if engine.ID_KEYS != IDENTITY_FIELDS:
        return 'unsupported_schema', []
    if not isinstance(current, dict) or not isinstance(planned, dict):
        return 'missing', []
    if set(current) != IDENTITY_FIELDS or set(planned) != IDENTITY_FIELDS:
        return 'unsupported_schema', []
    changed = sorted(key for key in IDENTITY_FIELDS if current[key] != planned[key])
    return ('different' if changed else 'equal'), changed


def execute():
    instrument(engine, 'identity', 'identity')
    instrument(engine.ci, 'verify_checkout', 'checkout_before')
    instrument(engine, 'history_weights', 'history')
    instrument(engine, 'validate_plan', 'plan')
    instrument(engine, 'probe', 'pytest_process')
    instrument(engine, 'validate_collection', 'collection_validation')
    instrument(engine, 'validate_run', 'run_validation')
    instrument(engine, 'compare', 'compare')
    observed_identity = {}
    original_identity = engine.identity
    @functools.wraps(original_identity)
    def capture_identity(*args, **kwargs):
        result = original_identity(*args, **kwargs)
        try:
            observed_identity['value'] = copy.deepcopy(result)
        except Exception:
            observed_identity.clear()
        return result
    engine.identity = capture_identity
    original_validate_plan = engine.validate_plan
    @functools.wraps(original_validate_plan)
    def capture_plan(*args, **kwargs):
        result = original_validate_plan(*args, **kwargs)
        try:
            current = observed_identity.get('value')
            plan = args[0] if args else kwargs.get('manifest')
            planned = plan.get('identity') if isinstance(plan, dict) else None
            status, names = identity_diff(current, planned)
            state['identity_comparison'] = status
            state['identity_mismatch_fields'] = names
        except Exception:
            state['identity_comparison'] = 'unavailable'
            state['identity_mismatch_fields'] = []
        return result
    engine.validate_plan = capture_plan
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
            # Preserve the report via a constant-work hard link only. JSON parsing
            # occurs after engine.main and outside probe's measured subprocess time.
            try:
                source = Path(marker)
                link = Path(os.environ['CI_346_DIAG'] + '.observer')
                if not stat.S_ISREG(source.lstat().st_mode):
                    raise OSError('not a regular file')
                os.link(source, link, follow_symlinks=False)
                state['observer'] = 'captured'
            except (OSError, KeyError):
                state['observer'] = 'capture_unavailable'
            return result
        except BaseException as exc:
            state['exception'] = type(exc).__name__ if type(exc).__name__ in (
                'OSError', 'TimeoutExpired') else 'Other'
            raise
    subprocess.run = capture
    failed = False
    try:
        engine.main()
    except BaseException:
        failed = True
        raise
    finally:
        subprocess.run = original_run
        try:
            dest = Path(os.environ['CI_346_DIAG'])
            observer_link = Path(str(dest) + '.observer')
            if failed and state['observer'] == 'captured':
                report_summary(observer_link)
            try:
                observer_link.unlink(missing_ok=True)
            except OSError:
                pass
            # The workflow supplies a new file in an external runner temp directory.
            with dest.open('x') as out:
                json.dump(state, out, sort_keys=True, separators=(',', ':'))
                out.write('\n')
        except (OSError, KeyError):
            print('Diagnostic write failed.', file=sys.stderr)


if __name__ == '__main__':
    execute()
