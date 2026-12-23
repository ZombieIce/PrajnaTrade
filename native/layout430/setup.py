"""Build a platform wheel on the engineering host, never during normal app install."""
import platform
import subprocess
from pathlib import Path

import pyarrow
from setuptools import Distribution, setup
from setuptools.command.build_py import build_py


class NativeDistribution(Distribution):
    def has_ext_modules(self):
        return True


class LayoutBuild(build_py):
    def run(self):
        if (platform.system(), platform.machine(), pyarrow.cpp_version) != ("Darwin", "arm64", "26.0.1"):
            raise RuntimeError("Unsupported layout wheel build target")
        super().run()
        lib = Path(pyarrow.__file__).parent
        binary = Path(self.build_lib) / "prajna_layout430" / "layout430"
        subprocess.run([
            "/usr/bin/clang++", "-std=c++20", "-arch", "arm64", "-I", pyarrow.get_include(),
            "layout430.cc", lib / "libparquet.2600.dylib", lib / "libarrow.2600.dylib",
            "-Wl,-rpath,@loader_path/../pyarrow", "-o", binary,
        ], check=True)


setup(packages=["prajna_layout430"], distclass=NativeDistribution, cmdclass={"build_py": LayoutBuild})
