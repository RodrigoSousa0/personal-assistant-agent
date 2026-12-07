"""Source hash of the committed app build (AD-36); written by app/scripts/build-meta.mjs."""

# A SHA-256 of the app sources, not a credential (the secret scan would read it as one).
SOURCE_SHA256 = (
    "09b773300b8861cbe189dcb9e528af64908fcc158553381f6db3ea41a62b05ae"  # pragma: allowlist secret
)
SOURCE_FILES = 144
OUTPUT_SHA256 = (
    "40c3b5db515ea3937b3f8a233f6fbd7e429f2b84d6c344ef6fa6395b1dcdb7ec"  # pragma: allowlist secret
)
OUTPUT_FILES = 20
