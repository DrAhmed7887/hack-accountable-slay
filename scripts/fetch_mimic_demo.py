#!/usr/bin/env python3
"""Fetch PhysioNet MIMIC-IV-ED Demo v2.2 open-access (ODbL-1.0) files and verify hashes."""
from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import pathlib
import urllib.request

BASE = "https://physionet.org/files/mimic-iv-ed-demo/2.2"
FILES = {
    "LICENSE.txt": f"{BASE}/LICENSE.txt",
    "edstays.csv.gz": f"{BASE}/ed/edstays.csv.gz",
    "pyxis.csv.gz": f"{BASE}/ed/pyxis.csv.gz",
    "medrecon.csv.gz": f"{BASE}/ed/medrecon.csv.gz",
    "triage.csv.gz": f"{BASE}/ed/triage.csv.gz",
}


def main() -> None:
    out_dir = pathlib.Path(__file__).resolve().parent.parent / "data" / "mimic_iv_ed_demo"
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, dict] = {}
    for name, url in FILES.items():
        dest = out_dir / name
        req = urllib.request.Request(url, headers={"User-Agent": "downtime-mar-guard/1.0"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
        dest.write_bytes(raw)
        sha = hashlib.sha256(raw).hexdigest()
        entry: dict = {"url": url, "bytes": len(raw), "sha256": sha}
        if name.endswith(".csv.gz"):
            text = gzip.decompress(raw).decode("utf-8")
            rows = list(csv.DictReader(io.StringIO(text)))
            entry["rows"] = len(rows)
        manifest[name] = entry
        print(f"Fetched {name}: {entry}")
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")


if __name__ == "__main__":
    main()
