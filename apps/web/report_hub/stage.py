"""Copy only the pinned inputs for one profile. No imports from report code."""

import argparse
import csv
from hashlib import sha256
from pathlib import Path


HUB = Path(__file__).resolve().parent
ROOT = HUB.parents[2]
MANIFEST = "12155db8f8231b2c269804c9bd2d8a3ca35674f4660c96f48bdae89addc47005"
COUNTS = {"comparison": 12, "classic": 97, "costs": 102}


def relative(name):
    path = Path(name)
    if path.is_absolute() or ".." in path.parts or str(path) != name:
        raise ValueError(f"invalid source map path: {name}")
    return path


def inputs(profile):
    manifest = (HUB / "inputs.tsv").read_bytes()
    if sha256(manifest).hexdigest() != MANIFEST:
        raise ValueError("unexpected report source map")
    scopes = {"cli"} if profile == "comparison" else {"cli", "hub", "common", profile}
    files = {}
    for row in csv.DictReader(manifest.decode("utf-8").splitlines(), delimiter="\t"):
        if row["scope"] not in scopes:
            continue
        source = ROOT / relative(row["source"])
        dest = relative(row["destination"])
        if dest in files or source.resolve(strict=True) != source or not source.is_file():
            raise ValueError(f"duplicate destination or invalid source: {dest}")
        data = source.read_bytes()
        if sha256(data).hexdigest() != row["sha256"]:
            raise ValueError(f"source mismatch for #{row['pr']} {dest}")
        files[dest] = data
    if len(files) != COUNTS[profile]:
        raise ValueError("incomplete report source map")
    return files


def stage(profile, out):
    if not out.is_absolute() or out.resolve().is_relative_to(ROOT):
        raise ValueError("use a new absolute directory outside the source copy")
    files = inputs(profile)
    out.mkdir()
    for name, data in files.items():
        target = out / name
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as output:
            output.write(data)
    actual = {p.relative_to(out) for p in out.rglob("*") if not p.is_dir()}
    if actual != files.keys():
        raise ValueError("unexpected staged files")
    for name, data in files.items():
        if (out / name).read_bytes() != data:
            raise ValueError(f"staged bytes changed: {name}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", choices=COUNTS)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    stage(args.profile, args.out)
