"""Source hash of the committed app build (AD-36); written by app/scripts/build-meta.mjs."""

# A SHA-256 of the app sources, not a credential (the secret scan would read it as one).
SOURCE_SHA256 = (
    "072949a999cec06d9111624da4f42c3e231518cae97ad969f60eb7103a412f0f"  # pragma: allowlist secret
)
SOURCE_FILES = 99
OUTPUT_SHA256 = (
    "cdf813e083eb157bb22df97963721daf4abb675111bf91aa97fc95e6d7191b13"  # pragma: allowlist secret
)
OUTPUT_FILES = 16
