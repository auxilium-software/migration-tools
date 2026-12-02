from enum import Enum


class CaseStatus(str, Enum):
    STAGING = "Staging"
    OPEN = "Open"
    CLOSED = "Closed"
    ARCHIVED = "Archived"
