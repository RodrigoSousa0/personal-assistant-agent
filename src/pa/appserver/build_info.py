"""Source hash of the committed app build (AD-36); written by app/scripts/build-meta.mjs."""

# A SHA-256 of the app sources, not a credential (the secret scan would read it as one).
SOURCE_SHA256 = (
    "b21365590d59c6dd9e25cc9fd3c8418229e2f606df357a5c16f3888c852762bb"  # pragma: allowlist secret
)
SOURCE_FILES = 120
OUTPUT_SHA256 = (
    "10eac87a5742abd2207e55e31cc6b77014baeac54962b6335f74927755245552"  # pragma: allowlist secret
)
OUTPUT_FILES = 20
