#!/usr/bin/env python3
"""Record actual staged reference master hashes in native build verification."""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import re

MASTER_NAMES = ('artists.sqlite', 'cities.sqlite', 'venues.sqlite', 'events.txt')
MARKER = 'Native staged reference master SHA-256:'


def record(root: Path, build: int) -> None:
    report = root / f'BUILD_VERIFICATION_v{build}.txt'
    manifest = root / f'SHA256SUMS_v{build}.txt'
    contents = report.read_text(encoding='utf-8')
    if MARKER in contents:
        raise ValueError('Reference provenance already recorded; start from a clean source snapshot.')
    entries = []
    for name in MASTER_NAMES:
        path = root / 'TLO_DBs' / name
        if path.is_symlink() or not path.is_file() or path.stat().st_size == 0:
            raise ValueError(f'Missing or unsafe staged reference master: {path}')
        with path.open('rb') as handle:
            entries.append(f'  {name}: {hashlib.file_digest(handle, "sha256").hexdigest()}')
    updated = contents.rstrip() + '\n\n' + MARKER + '\n' + '\n'.join(entries) + '\n'
    # Preserve auditability of the source report in the staged snapshot; the
    # delivered solution ZIP is never modified.
    sums = manifest.read_text(encoding='utf-8')
    pattern = rf'(?m)^[a-fA-F0-9]{{64}}  {re.escape(report.name)}$'
    if len(re.findall(pattern, sums)) != 1:
        raise ValueError(f'Source checksums lack exactly one entry for {report.name}')
    digest = hashlib.sha256(updated.encode('utf-8')).hexdigest()
    report.write_bytes(updated.encode('utf-8'))
    manifest.write_bytes(re.sub(pattern, f'{digest}  {report.name}', sums).encode('utf-8'))
    print(MARKER + '\n' + '\n'.join(entries))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-root', type=Path, required=True)
    parser.add_argument('--build-number', type=int, required=True)
    args = parser.parse_args()
    record(args.source_root, args.build_number)
