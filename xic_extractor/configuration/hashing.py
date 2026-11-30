import hashlib


def compute_target_config_hash(target_csv: bytes) -> str:
    """SHA-256[:8] hex of target CSV byte content only."""
    return hashlib.sha256(target_csv).hexdigest()[:8]
