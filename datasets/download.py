"""Fetch verified Zenodo archives without extracting them."""

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

RAW = Path(__file__).parent / "raw"


def fetch(record):
    url = f"https://zenodo.org/api/records/{record}"
    curl = ["curl", "-fsSL", "--retry", "4"]
    for item in json.loads(subprocess.check_output(curl + [url]))["files"]:
        name = item["key"]
        if record == 14590730 and name != "RE2-SS.zip":
            continue
        path = RAW / Path(name).name
        if not path.exists():
            if shutil.disk_usage(RAW).free < item["size"] + 2_000_000_000:
                raise OSError("Insufficient free space")
            tmp = path.with_suffix(".part")
            for attempt in range(5):
                result = subprocess.run(
                    curl
                    + [
                        "--speed-limit",
                        "5000",
                        "--speed-time",
                        "30",
                        "-C",
                        "-",
                        "-o",
                        tmp,
                        f"https://zenodo.org/records/{record}/files/{name}?download=1",
                    ]
                )
                if result.returncode not in (18, 28) or attempt == 4:
                    result.check_returncode()
                    break
        else:
            tmp = path
        with tmp.open("rb") as f:
            if "md5:" + hashlib.file_digest(f, "md5").hexdigest() != item["checksum"]:
                raise ValueError(name)
        tmp.replace(path)
        print(name, flush=True)


if __name__ == "__main__":
    RAW.mkdir(exist_ok=True)
    for record in (14590730, 8275861):
        fetch(record)
