"""Pure interaction decisions shared by the GTK and Qt dictation overlays."""
from __future__ import annotations


def enter_action(final_text: str | None, retry_action: str | None) -> str | None:
    if retry_action == "send":
        return "retry-send"
    if final_text:
        return "send"
    if retry_action == "transcribe":
        return "retry-transcription"
    return None


def can_cancel(final_text: str | None, retry_action: str | None,
               typing_active: bool) -> bool:
    return bool(final_text or retry_action or typing_active)
