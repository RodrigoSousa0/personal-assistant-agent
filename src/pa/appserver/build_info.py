"""Source hash of the committed app build (AD-36); written by app/scripts/build-meta.mjs."""

# A SHA-256 of the app sources, not a credential (the secret scan would read it as one).
SOURCE_SHA256 = (
    "4b32f58eb55d70cffbc058a0ad925931f7f72533a28bcb96d647e8f30c32fad3"  # pragma: allowlist secret
)
SOURCE_FILES = 111
OUTPUT_SHA256 = (
    "d95857d2c3fc352624e7bbe40a850a5f4e1a6faf9b58fec9a9cea8ebce9ff011"  # pragma: allowlist secret
)
OUTPUT_FILES = 20
