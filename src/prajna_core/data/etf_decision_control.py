"""Live, fail-closed control reads during a single in-memory ETF ledger."""

import os
import stat
from contextlib import contextmanager
from dataclasses import dataclass

from prajna_core.data.local_evidence import read_local_packet_at
from prajna_core.workspace.storage import open_existing_directory


class DecisionStopped(RuntimeError):
    """Abort the run, never turn a control failure into a saved strategy failure."""


def _identity(info, mode):
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != mode:
        raise DecisionStopped("Private ETF decision control permissions changed")
    return info.st_dev, info.st_ino, info.st_ctime_ns


@dataclass(frozen=True)
class ControlBinding:
    """Identities observed on admission, before reading the source. Never a grant."""

    directory: tuple
    origin: tuple
    source: tuple
    parent: tuple | None = None

    def matches(self, source_path):
        parent = self.parent[0] if self.parent else None
        return self == bind_controls(source_path.parent, source_path.name, parent)


def bind_controls(folder, source, parent=None):
    fd = open_existing_directory(folder)
    try:
        return ControlBinding(
            _identity(os.fstat(fd), 0o700),
            _identity(os.stat("origin.json", dir_fd=fd, follow_symlinks=False), 0o600),
            _identity(os.stat(source, dir_fd=fd, follow_symlinks=False), 0o600),
            (parent, _identity(os.stat(parent, dir_fd=fd, follow_symlinks=False), 0o600)) if parent else None,
        )
    finally:
        os.close(fd)


@contextmanager
def decision_control(folder, expected, current, binding):
    """Reopen every control against the original admission on every decision."""
    directory = binding.directory
    pins = {"origin.json": binding.origin}
    if binding.parent:
        parent, identity = binding.parent
        pins[parent] = identity
    remaining = expected.keys() - pins.keys()
    if len(remaining) != 1 or not pins.keys() <= expected.keys():
        raise DecisionStopped("Incomplete ETF decision control set")
    pins[remaining.pop()] = binding.source
    try:
        active = True

        def check():
            if not active:
                raise DecisionStopped("Closed ETF decision scope")
            try:
                current()
                fd = open_existing_directory(folder)
                try:
                    if _identity(os.fstat(fd), 0o700) != directory:
                        raise DecisionStopped("Changed ETF decision directory")
                    if any(n.startswith("withdrawn-") and n.endswith(".json") for n in os.listdir(fd)):
                        raise DecisionStopped("Changed ETF decision withdrawal index")
                    for name, raw in expected.items():
                        if (read_local_packet_at(fd, name, "ETF decision", limit=len(raw), private=True) != raw
                                or _identity(os.stat(name, dir_fd=fd, follow_symlinks=False), 0o600) != pins[name]):
                            raise DecisionStopped("Changed ETF decision evidence")
                    if (_identity(os.fstat(fd), 0o700) != directory
                            or not os.path.samestat(os.fstat(fd), os.stat(folder, follow_symlinks=False))):
                        raise DecisionStopped("Changed ETF decision binding")
                finally:
                    os.close(fd)
                current()
            except (OSError, ValueError) as error:
                raise DecisionStopped("Cannot confirm ETF decision controls") from error

        check()
        try:
            yield check
        finally:
            check()
    finally:
        active = False
