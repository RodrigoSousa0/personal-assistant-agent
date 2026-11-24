"""Source hash of the committed app build (AD-36); written by app/scripts/build-meta.mjs."""

# A SHA-256 of the app sources, not a credential (the secret scan would read it as one).
SOURCE_SHA256 = (
    "8cfae80138055daaed2caf8868e7f686a9d60534daee1523327950f5cf628964"  # pragma: allowlist secret
)
SOURCE_FILES = 26
OUTPUT_SHA256 = (
    "fe8c35c2e6ee0f82c2424df2e72b23e1f2413b5af6212b88ab8f3718305751fd"  # pragma: allowlist secret
)
OUTPUT_FILES = 27
