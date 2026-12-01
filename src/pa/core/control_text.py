"""Model control markup in third-party text (shared by chat, triage and the specialist)."""

from __future__ import annotations

# What the model's tokenizer treats as control text. Source text must not be able to open a turn,
# a tool call or a thinking block. A fixed vocabulary of the model's own markup: structure, not
# the owner's language.
SPECIAL_TOKENS = (
    "<|im_start|>",
    "<|im_end|>",
    "<|endoftext|>",
    "<|object_ref_start|>",
    "<|object_ref_end|>",
    "<|box_start|>",
    "<|box_end|>",
    "<|quad_start|>",
    "<|quad_end|>",
    "<|vision_start|>",
    "<|vision_end|>",
    "<|vision_pad|>",
    "<|image_pad|>",
    "<|video_pad|>",
    "<|fim_prefix|>",
    "<|fim_middle|>",
    "<|fim_suffix|>",
    "<|fim_pad|>",
    "<|repo_name|>",
    "<|file_sep|>",
    "<tool_call>",
    "</tool_call>",
    "<tool_response>",
    "</tool_response>",
    "<think>",
    "</think>",
    "<tools>",
    "</tools>",
)


def strip_special(text: str) -> str:
    """Remove the model's control markup from source text, repeatedly (a removal can join two
    halves into a new token). Generic `<|...|>` markers go too."""
    previous = None
    while previous != text:
        previous = text
        for token in SPECIAL_TOKENS:
            text = text.replace(token, " ")
        # The pack's own fence: its marker is random, but the opening is never source text.
        text = text.replace("</data-", " ").replace("<data-", " ")
        start = text.find("<|")
        while start >= 0:
            stop = text.find("|>", start + 2)
            if stop < 0 or stop - start > 40:
                text = text[:start] + " " + text[start + 2 :]
            else:
                text = text[:start] + " " + text[stop + 2 :]
            start = text.find("<|")
    return text
