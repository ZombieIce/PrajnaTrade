"""Host matrix for exercising the bundled encoder, independent of its implementation."""
import platform
import sys


def native_layout_host():
    return (sys.platform == "darwin" and platform.machine() == "arm64"
            and sys.implementation.name == "cpython" and sys.version_info[:2] == (3, 12)
            and int(platform.release().split(".")[0]) >= 25)
