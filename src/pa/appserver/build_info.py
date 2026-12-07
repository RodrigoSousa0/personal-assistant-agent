"""Source hash of the committed app build (AD-36); written by app/scripts/build-meta.mjs."""

# A SHA-256 of the app sources, not a credential (the secret scan would read it as one).
SOURCE_SHA256 = (
    "646d66ca76d0c4823712698c98423743e3a8b485e18ed08551b5968b86eee239"  # pragma: allowlist secret
)
SOURCE_FILES = 144
OUTPUT_SHA256 = (
    "8e06b24df4b88e62d7fcba1a4c4ccad0d76eb67a2b09b19c33a8aebdd56c4025"  # pragma: allowlist secret
)
OUTPUT_FILES = 20
