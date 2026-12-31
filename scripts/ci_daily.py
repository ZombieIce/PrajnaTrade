"""Provision signed extensions on clean CI hosts before offline daily tests."""

import gzip
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

import duckdb


def main():
    # The DuckDB HTTPS installer itself needs httpfs on an empty runner.
    with TemporaryDirectory() as tmp, duckdb.connect(config={"autoinstall_known_extensions": False}) as db:
        version = db.execute("pragma version").fetchone()[0]
        platform = db.execute("pragma platform").fetchone()[0]
        for name in ("sqlite_scanner", "ducklake"):
            path = Path(tmp) / f"{name}.duckdb_extension"
            url = f"https://extensions.duckdb.org/{version}/{platform}/{path.name}.gz"
            archive = path.with_suffix(".gz")
            subprocess.run(
                ["curl", "-qfsS", "--max-time", "90", "--output", archive, url], check=True
            )
            with gzip.open(archive) as data, path.open("xb") as out:
                shutil.copyfileobj(data, out)
            db.install_extension(str(path))
            db.load_extension(name)


if __name__ == "__main__":
    main()
