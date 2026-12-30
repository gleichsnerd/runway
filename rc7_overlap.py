"""Read-only screening of trusted bound-run projections."""


def pairs(rows):
    """Return candidate pairs only. Caller must pin board, project and revision.

    Require a trusted join on both task and current run, with a real worker_bound
    event after claim. A match alone proves neither safe admission nor release.
    """
    rows = list(rows)
    seen = set()
    for run, card, profile, bound, end, status in rows:
        if (type(run) is not int or run <= 0 or run in seen
                or not all(type(token) is str and token.strip() for token in (card, profile, status))
                or type(bound) is not int or bound < 0
                or (status == 'done' and (type(end) is not int or end < bound))):
            raise ValueError('ambiguous bound interval')
        seen.add(run)
    active = {}
    matches = []
    for run, card, profile, bound, end, status in sorted(rows, key=lambda row: row[3]):
        # Sorted by start, so both ends must exceed this later start.
        if status != 'done' or end <= bound:
            continue
        prior = [item for item in active.get(profile, []) if item[2] > bound]
        for other, task, _ in prior:
            if task != card:
                matches.append((other, run))
        active[profile] = prior + [(run, card, end)]
    return matches
