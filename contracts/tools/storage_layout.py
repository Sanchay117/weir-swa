#!/usr/bin/env python3
"""ERC-7201 storage layout gate mirroring filecoin-project/solstice/tools/storage_layout.py."""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROBE = "StorageLayoutProbe"
OUT = ROOT / "storage-layout" / "layout.json"
NAMESPACE_RE = re.compile(r"@custom:storage-location\s+erc7201:(\S+)[^{]*?struct\s+([A-Za-z0-9_]+)\s*\{", re.S)


def compiler_layout():
    cmd = ["forge", "inspect", PROBE, "storageLayout", "--json"]
    result = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    if result.returncode != 0 and "storage layout missing from artifact" in result.stderr:
        subprocess.run(["forge", "clean"], cwd=ROOT, check=True, capture_output=True)
        result = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    if result.returncode != 0:
        print("forge inspect failed:", file=sys.stderr)
        print(result.stderr.strip()[-2000:], file=sys.stderr)
        sys.exit(1)
    return with_namespaces(normalize(json.loads(result.stdout)))


def normalize(layout):
    types = layout["types"]

    def describe(type_id):
        t = types[type_id]
        d = {"type": t["label"], "bytes": int(t["numberOfBytes"])}
        if "members" in t:
            d["members"] = [
                {"name": m["label"], "slot": int(m["slot"]), "offset": m["offset"], **describe(m["type"])}
                for m in t["members"]
            ]
        if "value" in t:
            d["value"] = describe(t["value"])
        if "base" in t:
            d["base"] = describe(t["base"])
        return d

    return [
        {"name": v["label"], "slot": int(v["slot"]), "offset": v["offset"], **describe(v["type"])}
        for v in layout["storage"]
    ]


def namespaces():
    found, by_id = {}, {}
    for path in sorted((ROOT / "src").rglob("*.sol")):
        for namespace_id, struct in NAMESPACE_RE.findall(path.read_text()):
            if struct in found:
                print(f"namespaced struct {struct} declared twice", file=sys.stderr)
                sys.exit(1)
            if namespace_id in by_id:
                print(f"duplicate namespace id {namespace_id!r}", file=sys.stderr)
                sys.exit(1)
            found[struct], by_id[namespace_id] = namespace_id, struct
    return found


def with_namespaces(layout):
    known = namespaces()
    probed = set()
    for e in layout:
        struct = e["type"].split(".")[-1]
        if struct in known:
            e["namespace"] = known[struct]
            probed.add(struct)
    missing = sorted(set(known) - probed)
    if missing:
        print("namespaced structs missing from StorageLayoutProbe.sol: " + ", ".join(missing), file=sys.stderr)
        sys.exit(1)
    return layout


def main(argv):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--check", action="store_true", help="fail if storage-layout/layout.json is stale")
    args = p.parse_args(argv)

    if args.check:
        committed = json.loads(OUT.read_text())
        current = compiler_layout()
        if committed != current:
            print("storage-layout/layout.json is stale; run tools/storage_layout.py", file=sys.stderr)
            return 1
        print("ERC-7201 storage layout snapshot is up to date")
        return 0

    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(compiler_layout(), indent=2) + "\n")
    print(f"wrote {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
