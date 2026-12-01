"""Distributions of measured files, using only counts already held in memory."""

from poma_estimate import measures as M

PAGE_BUCKETS = ("0", "1", "2-10", "11-100", "101-1000", "1001+")
DENSITY_BUCKETS = ("0", "1-199", "200-999", "1000+")
FIELDS = {"files", "bytes", "unreadable_files", "partial_files"}


def measured_distributions(report) -> dict:
    groups = {}
    for result in report.results:
        group, counts = M.counts_for_result(result)
        row = groups.setdefault(group, {"files": 0, "bytes": 0, "unreadable_files": 0,
                                       "partial_files": 0, "page_histogram": {}, "tokens_per_page": {}})
        row["files"] += 1
        row["bytes"] += result.size_bytes
        if result.error:
            row["unreadable_files"] += 1
            continue
        detail = result.detail
        row["partial_files"] += int(bool(detail.get("sampled") or detail.get("approx")))
        pages = detail.get("pages")
        if pages is not None:
            bucket = PAGE_BUCKETS[next((i for i, upper in enumerate((0, 1, 10, 100, 1000))
                                       if pages <= upper), 5)]
            row["page_histogram"][bucket] = row["page_histogram"].get(bucket, 0) + 1
        # Text tokens per page, not characters; media and archives have no text density.
        if "tokens" in counts:
            density = counts["tokens"] / max(1, pages or 1)
            bucket = DENSITY_BUCKETS[0 if density == 0 else 1 if density < 200 else 2 if density < 1000 else 3]
            row["tokens_per_page"][bucket] = row["tokens_per_page"].get(bucket, 0) + 1
    return groups


def valid_distributions(value, is_count) -> bool:
    if not isinstance(value, dict):
        return False
    for group, row in value.items():
        if group not in M.LABELS or not isinstance(row, dict):
            return False
        for key, counts in row.items():
            if key in FIELDS:
                if not is_count(counts):
                    return False
            elif key in ("page_histogram", "tokens_per_page"):
                buckets = PAGE_BUCKETS if key == "page_histogram" else DENSITY_BUCKETS
                if not isinstance(counts, dict) or not all(k in buckets and is_count(v) for k, v in counts.items()):
                    return False
            else:
                return False
    return True
