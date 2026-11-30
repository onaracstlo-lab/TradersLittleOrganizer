import hashlib

import pytest

from tools.record_reference_provenance import MASTER_NAMES, MARKER, record
from tlo_version import BUNDLE_BUILD
from tests import _release_artifacts as RA

pytestmark = pytest.mark.behavior


def test_staged_provenance_receipt_reconciles_report_checksum(tmp_path):
    report = tmp_path / RA.BUILD_VERIFICATION_FILENAME
    report.write_text('NOT RELEASE-ATTESTED\n', encoding='utf-8')
    manifest = tmp_path / f'SHA256SUMS_v{BUNDLE_BUILD}.txt'
    manifest.write_text(f'{hashlib.sha256(report.read_bytes()).hexdigest()}  {report.name}\n', encoding='utf-8')
    db = tmp_path / 'TLO_DBs'
    db.mkdir()
    for name in MASTER_NAMES:
        (db / name).write_bytes(name.encode())
    record(tmp_path, BUNDLE_BUILD)
    for name in MASTER_NAMES:
        assert f'{name}: {hashlib.sha256(name.encode()).hexdigest()}' in report.read_text(encoding="utf-8")
        assert (db / name).read_bytes() == name.encode()
    assert hashlib.sha256(report.read_bytes()).hexdigest() in manifest.read_text(encoding="utf-8")
    with pytest.raises(ValueError, match='already recorded'):
        record(tmp_path, BUNDLE_BUILD)


def test_missing_master_does_not_modify_receipt(tmp_path):
    report = tmp_path / RA.BUILD_VERIFICATION_FILENAME
    report.write_text('NOT RELEASE-ATTESTED\n', encoding="utf-8")
    with pytest.raises(ValueError, match='Missing or unsafe'):
        record(tmp_path, BUNDLE_BUILD)
    assert MARKER not in report.read_text(encoding="utf-8")
