from enum import Enum


class CaseTimelineEntryType(str, Enum):
    NOTE_USER = "Note.User"
    NOTE_SYSTEM = "Note.System"
