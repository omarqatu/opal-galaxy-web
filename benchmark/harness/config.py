"""Run configuration defaults, all overridable on the command line."""
from __future__ import annotations

DEFAULT_STRATEGIES = ("edge1536", "edge3072", "tiles4")

#: Candidate models for the comparison. Identifiers are configuration, never
#: constants in business logic: two of this family's identifiers were retired
#: or rerouted during 2026 alone.
CANDIDATE_MODELS = {
    "cheap": "gemini-3.1-flash-lite",
    "strong": "gemini-3.8-flash",
    "detection_reference": "gemini-helium",
    "local": "local-yunet",
}

#: Acceptance thresholds from the Phase 0 report, section 17.4.
ACCEPTANCE = {
    "A1_object_leaks": 0,
    "A3_pixels_changed_outside_redaction": 0,
    "A4_clean_controls_untouched": 1.0,
    "A5_max_false_positive_rate": 0.15,
    "A6_max_manual_review_rate": 0.20,
}
