import json
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from common.auxilium3.enums.case_access_role import CaseAccessRole
from common.auxilium3.enums.case_sensitivity import CaseSensitivity
from common.auxilium3.enums.case_status import CaseStatus
from common.auxilium3.enums.todo_priority import TodoPriority
from common.auxilium3.enums.todo_status import TodoStatus


@dataclass(frozen=True)
class RoleFlags:
    is_administrator: bool
    is_case_worker: bool
    is_case_worker_manager: bool
    allow_login: bool = True


class UnownedDataPointerAction(str, Enum):
    ATTACH_TO_RELATED_USER = "attachToRelatedUser"
    REPORT = "report"


class MappingSection(str, Enum):
    ACCOUNT_TYPES = "accountTypes"
    CASE_STATUSES = "caseStatuses"
    CASE_SENSITIVITIES = "caseSensitivities"
    CASE_USER_RELATIONS = "caseUserRelations"
    TODO_STATUSES = "todoStatuses"
    TODO_PRIORITIES = "todoPriorities"


class MappingError(Exception):
    pass


class Mapping:
    DEFAULT_KEY = "_default"

    def __init__(self, path: Path):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise MappingError(f"Mapping file {path} not found")
        except json.JSONDecodeError as e:
            raise MappingError(f"Mapping file {path} is not valid JSON: {e}")

        self.path = path
        self.missing: dict[MappingSection, set[str]] = {}

        self.account_types = {
            key: self._role_flags(key, value) for key, value in self._entries(raw, MappingSection.ACCOUNT_TYPES).items()
        }
        self.case_statuses = self._enum_entries(raw, MappingSection.CASE_STATUSES, CaseStatus)
        self.case_sensitivities = self._enum_entries(raw, MappingSection.CASE_SENSITIVITIES, CaseSensitivity)
        self.case_user_relations = self._enum_entries(raw, MappingSection.CASE_USER_RELATIONS, CaseAccessRole)
        self.todo_statuses = self._enum_entries(raw, MappingSection.TODO_STATUSES, TodoStatus, allow_default=True)
        self.todo_priorities = self._enum_entries(raw, MappingSection.TODO_PRIORITIES, TodoPriority, allow_default=True)

        self.property_labels: dict[str, str] = self._entries(raw, "propertyLabels")
        self.case_user_relation_labels: dict[str, str] = self._entries(raw, "caseUserRelationLabels")
        unowned = self._entries(raw, "unownedDataPointers")
        try:
            self.unowned_data_pointers = UnownedDataPointerAction(unowned.get("action", UnownedDataPointerAction.REPORT.value))
        except ValueError:
            allowed = ", ".join(a.value for a in UnownedDataPointerAction)
            raise MappingError(f"'unownedDataPointers.action' must be one of: {allowed}")
        users = self._entries(raw, "users")
        self.must_change_password = bool(users.get("mustChangePassword", True))
        self.mark_email_addresses_verified = bool(users.get("markEmailAddressesVerified", True))

    ####################################################################################################
    # LOADING
    @staticmethod
    def _entries(raw: dict, section: "MappingSection | str") -> dict:
        name = section.value if isinstance(section, MappingSection) else section
        value = raw.get(name, {})
        if not isinstance(value, dict):
            raise MappingError(f"'{name}' in the mapping file must be an object")
        return {k: v for k, v in value.items() if not k.startswith("_") or k == Mapping.DEFAULT_KEY}

    def _enum_entries(self, raw: dict, section: MappingSection, enum_type: type[Enum], allow_default: bool = False) -> dict:
        result = {}
        for key, value in self._entries(raw, section).items():
            if key == self.DEFAULT_KEY and not allow_default:
                raise MappingError(f"'{section.value}' does not support a {self.DEFAULT_KEY} - map each value explicitly")
            try:
                result[key] = enum_type(value)
            except ValueError:
                allowed = ", ".join(e.value for e in enum_type)
                raise MappingError(f"'{section.value}.{key}' is {value!r}; it must be one of: {allowed}")
        return result

    @staticmethod
    def _role_flags(key: str, value) -> RoleFlags:
        if not isinstance(value, dict):
            raise MappingError(f"'accountTypes.{key}' must be an object of role flags")
        unknown = set(value) - {"isAdministrator", "isCaseWorker", "isCaseWorkerManager", "allowLogin"}
        if unknown:
            raise MappingError(f"'accountTypes.{key}' has unknown keys: {sorted(unknown)}")
        return RoleFlags(
            is_administrator=bool(value.get("isAdministrator", False)),
            is_case_worker=bool(value.get("isCaseWorker", False)),
            is_case_worker_manager=bool(value.get("isCaseWorkerManager", False)),
            allow_login=bool(value.get("allowLogin", True)),
        )

    ####################################################################################################
    # LOOKUPS
    def _lookup(self, section: MappingSection, table: dict, value, use_default: bool = False):
        key = "" if value is None else str(value)
        if key in table:
            return table[key]
        for candidate, mapped in table.items():  # forgiving about case, never about spelling
            if candidate != self.DEFAULT_KEY and candidate.casefold() == key.casefold():
                return mapped
        if use_default and self.DEFAULT_KEY in table:
            return table[self.DEFAULT_KEY]
        self.missing.setdefault(section, set()).add(key)
        return None

    def role_flags(self, account_type) -> RoleFlags | None:
        return self._lookup(MappingSection.ACCOUNT_TYPES, self.account_types, account_type)

    def case_status(self, status) -> CaseStatus | None:
        return self._lookup(MappingSection.CASE_STATUSES, self.case_statuses, status)

    def case_sensitivity(self, sensitivity) -> CaseSensitivity | None:
        return self._lookup(MappingSection.CASE_SENSITIVITIES, self.case_sensitivities, sensitivity)

    def case_user_relation(self, relation_type) -> CaseAccessRole | None:
        return self._lookup(MappingSection.CASE_USER_RELATIONS, self.case_user_relations, relation_type)

    def todo_status(self, status) -> TodoStatus | None:
        return self._lookup(MappingSection.TODO_STATUSES, self.todo_statuses, status, use_default=status in (None, ""))

    def todo_priority(self, priority) -> TodoPriority | None:
        return self._lookup(MappingSection.TODO_PRIORITIES, self.todo_priorities, priority, use_default=priority in (None, ""))

    def case_user_relation_label(self, relation_type: str) -> str | None:
        """Display name to flag this relation on the case with, or None if it isn't flagged."""
        for key, label in self.case_user_relation_labels.items():
            if key.casefold() == (relation_type or "").casefold():
                return label
        return None

    def property_label(self, data_type: str) -> str:
        return self.property_labels.get(data_type) or data_type.replace("_", " ").title()

    def describe_missing(self) -> str:
        lines = [f"The mapping file {self.path} doesn't cover these Auxilium 1 values:"]
        for section, values in sorted(self.missing.items(), key=lambda kv: kv[0].value):
            shown = ", ".join(repr(v) for v in sorted(values))
            lines.append(f"    {section.value}: {shown}")
        lines.append("Add them to the mapping file and re-run from the plan stage (--from-stage plan).")
        return "\n".join(lines)
