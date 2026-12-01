import pytest

from poma_estimate import scancode
from poma_estimate.credit_math import CreditBand
from poma_estimate.detail_counts import measured_distributions
from poma_estimate.scan import FileResult, ScanReport
from pathlib import Path


def test_distributions_use_measured_counts_and_skip_unreadable_detail():
    report = ScanReport(results=[
        FileResult(Path("private.pdf"), "pdf", 100, CreditBand(1, 1, 1),
                   {"pages": p, "body_tokens_extracted": t, "sampled": True})
        for p, t in [(1, 0), (2, 200), (20, 10000), (200, 200000), (2000, 0)]
    ])
    report.results.append(FileResult(Path("bad.pdf"), "pdf", 10, CreditBand(0, 0, 0), {}, "private error"))
    counts = measured_distributions(report)
    row = counts["pdf"]
    assert row["page_histogram"] == {"1": 1, "2-10": 1, "11-100": 1, "101-1000": 1, "1001+": 1}
    assert row["tokens_per_page"] == {"0": 2, "1-199": 1, "200-999": 1, "1000+": 1}
    assert row["files"] == 6 and row["unreadable_files"] == 1 and row["partial_files"] == 5
    payload = {"schema": scancode.SCHEMA, "measured_distributions": counts}
    assert scancode.decode(scancode.encode(payload)) == payload


@pytest.mark.parametrize("row", [{"page_histogram": {"private": 1}}, {"tokens_per_page": {"0": -1}},
                                  {"files": "private"}, {"path": 3}])
def test_distribution_decoder_rejects_unexpected_fields(row):
    with pytest.raises(ValueError):
        scancode.decode(scancode.encode({"schema": scancode.SCHEMA, "measured_distributions": {"pdf": row}}))


def test_scan_3_still_decodes():
    payload = {"schema": "scan-3", "counts": {"image": {"files": 1, "frames": 1}}}
    assert scancode.decode(scancode.encode(payload)) == payload
