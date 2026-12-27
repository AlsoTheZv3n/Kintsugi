"""``run.status`` aus dem Ausgang eines Laufs — genau eine Stelle (I1.4.6).

docs/04-self-healing.md §Negativtests und docs/03-data-model.md §Laeufe. Die
Praezedenz ist die ganze Regel: eine unbehandelte Ausnahme ist ``failed``; ein
Nicht-``ok``-Verdikt (blocked/unreachable/rate_limited/soft_404/quota) oder ein
Teilausfall ist ``degraded``, nie ``failed``; ``failed`` bleibt der zu niedrigen
Zeilenzahl bei ``ok``-Verdikt ohne Teilausfall vorbehalten.

Runner und Mutations-Harness (``harness/simulate.py``) lesen dieselbe Funktion —
sonst pruefte der Harness eine Statusregel, die der Runner gar nicht anwendet.
"""

from __future__ import annotations

__all__ = ["final_status"]


def final_status(*, has_error: bool, verdict_non_ok: bool, partial: bool, meets_min: bool) -> str:
    """Der Status eines abgeschlossenen Laufs: ``ok`` | ``degraded`` | ``failed``."""
    if has_error:
        return "failed"
    if verdict_non_ok:
        return "degraded"
    if partial:
        return "degraded"
    if not meets_min:
        return "failed"
    return "ok"
