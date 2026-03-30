"""Document extraction — outputs confidence in 0.0–1.0."""
def extract_confidence(raw: float) -> float:
    return min(1.0, max(0.0, raw))
