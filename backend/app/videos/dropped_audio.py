"""User-facing record of audio left out of a scene clip (KAN-544).

Stored on each ``video_data.scene_videos[]`` entry. Messages are fixed text so
that internal paths, URLs and exception/provider text can never reach users.
"""

from typing import Dict, Optional

AUDIO_TOO_LONG = "audio_too_long"
AUDIO_UNREADABLE = "audio_unreadable"
AUDIO_PAD_FAILED = "audio_pad_failed"
PROVIDER_REJECTED_AUDIO = "provider_rejected_audio"

_MESSAGES = {
    AUDIO_TOO_LONG: "The audio is longer than this video model allows.",
    AUDIO_UNREADABLE: "The audio file could not be read.",
    AUDIO_PAD_FAILED: (
        "The audio is shorter than this video model requires and could not be extended."
    ),
    PROVIDER_REJECTED_AUDIO: "The video provider rejected the audio's length.",
}


def dropped_audio_record(reason: Optional[str]) -> Optional[Dict[str, str]]:
    if not reason:
        return None
    return {"reason": reason, "message": _MESSAGES[reason]}
