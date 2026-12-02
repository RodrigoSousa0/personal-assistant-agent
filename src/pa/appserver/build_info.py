"""Source hash of the committed app build (AD-36); written by app/scripts/build-meta.mjs."""

# A SHA-256 of the app sources, not a credential (the secret scan would read it as one).
SOURCE_SHA256 = (
    "703fc8efa1454767da4b8ee10dd1a233ee551344223f22396ddbc2189c48ca60"  # pragma: allowlist secret
)
SOURCE_FILES = 99
OUTPUT_SHA256 = (
    "9d7fb4a99c49b94061a636e4aa4f3aafe00b46c02c9f142eb3e6262225b4d532"  # pragma: allowlist secret
)
OUTPUT_FILES = 16
