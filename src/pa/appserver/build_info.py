"""Source hash of the committed app build (AD-36); written by app/scripts/build-meta.mjs."""

# A SHA-256 of the app sources, not a credential (the secret scan would read it as one).
SOURCE_SHA256 = (
    "a83d19dc2a6b806cbaab96e9f3b4cf488ed5b0fb70f7eae020ff8dc94d616cd7"  # pragma: allowlist secret
)
SOURCE_FILES = 111
OUTPUT_SHA256 = (
    "240f5396694aa65c084329d68ea000fed6c069f8f38402c97c10168300e93c1a"  # pragma: allowlist secret
)
OUTPUT_FILES = 20
