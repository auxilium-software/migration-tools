from enum import Enum


class CaseAccessRole(str, Enum):
    CLIENT = "client"   # case__clients
    WORKER = "worker"   # case__workers
    IGNORE = "ignore"   # not migrated (reported)
