import hashlib
import json
import mimetypes
import re
import uuid
from datetime import date, datetime, timezone

from common.auxilium1.common.file_header import read_metadata
from common.auxilium1.enums.data_location import DataLocation
from common.auxilium1.enums.data_type import DataType
from common.auxilium1.enums.object_schema import ObjectSchema
from common.auxilium1.enums.relation_type import RelationType
from common.auxilium3.enums.additional_property_content_type import AdditionalPropertyContentType
from common.auxilium3.enums.case_access_role import CaseAccessRole
from common.auxilium3.enums.case_sensitivity import CaseSensitivity
from common.auxilium3.enums.case_status import CaseStatus
from common.auxilium3.enums.case_timeline_entry_type import CaseTimelineEntryType
from common.auxilium3.enums.data_enumerator_scope import DataEnumeratorScope
from common.auxilium3.enums.database_object_type import DatabaseObjectType
from common.auxilium3.enums.todo_status import TodoStatus
from common.auxilium3.target_schema import TARGET_TABLES, empty_plan_tables
from common.auxilium3.uuid_utilities import UUIDUtilities
from common.enums.dump_file import DumpFile
from common.superclasses.migration_step import MigrationStep
from runners.auxilium_1_to_3.mapping import Mapping


SUPPORTED_LANGUAGES = ("en-GB", "cy-GB")
SUPPORTED_PASSWORD_HASH_PREFIXES = ("$argon2", "$2a$", "$2b$", "$2y$")  # what PasswordService.VerifyPassword accepts

DATE_ONLY = re.compile(r"\d{4}-\d{2}-\d{2}")
UK_POSTCODE = re.compile(r"\b([A-Z]{1,2}[0-9][A-Z0-9]?)\s*([0-9][A-Z]{2})\b", re.IGNORECASE)

# Auxilium 1 WEMWBS keys -> user__wemwbs_assessments columns
WEMWBS_COLUMNS = {
    "optimism": "optimism_score",
    "usefulness": "usefulness_score",
    "relaxed": "relaxed_score",
    "interested_in_people": "interested_in_people_score",
    "spare_energy": "spare_energy_score",
    "problem_handling": "problem_handling_score",
    "clear_thought": "clear_thought_score",
    "feeling_good_self": "feeling_good_self_score",
    "feeling_close_to_people": "feeling_close_to_people_score",
    "confidence": "confidence_score",
    "make_up_own_mind": "making_up_own_mind_score",
    "feeling_loved": "feeling_loved_score",
    "interested_in_new_things": "interested_in_new_things_score",
    "feeling_cheerful": "feeling_cheerful_score",
}

# Auxilium 1 kept these JSON documents without a fixed schema across versions, so accept the spellings seen
# in the wild; whatever isn't consumed is listed in the report rather than silently dropped.
MESSAGE_SUBJECT_KEYS = ("subject", "title", "heading")
MESSAGE_BODY_KEYS = ("content", "body", "message", "text", "html")
MESSAGE_SENDER_KEYS = ("sender", "senderUuid", "sender_uuid", "from", "author", "authorUuid", "fromUuid")
MESSAGE_URGENT_KEYS = ("urgent", "isUrgent", "is_urgent")
TIMESTAMP_KEYS = ("timestamp", "sentAt", "sent_at", "date", "occurredAt", "occurred_at", "created", "createdAt")

TIMELINE_TITLE_KEYS = ("title", "summary", "heading")
TIMELINE_DESCRIPTION_KEYS = ("description", "body", "content", "text", "note")
AUTHOR_KEYS = ("author", "authorUuid", "createdBy", "created_by", "user", "userUuid")

TODO_SUMMARY_KEYS = ("summary", "title", "name", "task")
TODO_DESCRIPTION_KEYS = ("description", "details", "notes", "body", "text")
TODO_STATUS_KEYS = ("status", "state")
TODO_COMPLETED_KEYS = ("completed", "done", "isCompleted", "is_completed", "complete")
TODO_DUE_KEYS = ("due", "dueDate", "due_date", "deadline", "dueAt", "due_at")
TODO_ASSIGNEE_KEYS = ("assignee", "assignedTo", "assigned_to", "assignedToUuid", "assigneeUuid")
TODO_PRIORITY_KEYS = ("priority",)
TODO_COMPLETED_AT_KEYS = ("completedAt", "completed_at")
TODO_COMPLETED_BY_KEYS = ("completedBy", "completed_by", "completedByUuid")


class PlanError(Exception):
    pass


class Step5BuildPlan(MigrationStep):
    def __init__(self, configuration):
        super().__init__(configuration)
        self.mapping = Mapping(configuration.mapping_file)
        self.tables = empty_plan_tables()
        self.lfs_files = []
        self.warnings = []
        self.unmigrated = {}
        self.fatal = []
        self.flagged_case_relations = []

    ####################################################################################################
    # REPORTING
    def warn(self, category: str, subject: str | None, message: str) -> None:
        self.warnings.append({"category": category, "subject": subject, "message": message})

    def not_migrated(self, category: str, entry) -> None:
        self.unmigrated.setdefault(category, []).append(entry)

    ####################################################################################################
    # VALUE HELPERS
    def utc(self, value, subject: str | None = None) -> str | None:
        if value is None or value == "":
            return None
        try:
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return datetime.fromtimestamp(value, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            if isinstance(value, str) and value.strip().isdigit():
                return datetime.fromtimestamp(int(value.strip()), tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            if isinstance(value, str) and DATE_ONLY.fullmatch(value.strip()):
                # a calendar date (e.g. a due date) has no time zone - don't let BST move it to the day before
                return f"{date.fromisoformat(value.strip()).isoformat()} 00:00:00"
            return self.to_utc_mysql_datetime(str(value).strip())
        except (ValueError, OverflowError, OSError):
            self.warn("unparseable-timestamp", subject, f"{value!r} isn't a timestamp; left empty")
            return None

    def parse_date(self, value, subject: str | None) -> str | None:
        if value is None or str(value).strip() == "":
            return None
        text = str(value).strip()
        for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y", "%d.%m.%Y"):
            try:
                return datetime.strptime(text, fmt).date().isoformat()
            except ValueError:
                pass
        try:
            return datetime.fromisoformat(text).date().isoformat()
        except ValueError:
            self.warn("unparseable-date-of-birth", subject, f"{text!r} isn't a date; left empty")
            return None

    @staticmethod
    def as_text(value) -> str:
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        return json.dumps(value, ensure_ascii=False)

    @staticmethod
    def parse_json_document(raw) -> dict | None:
        if isinstance(raw, dict):
            return raw
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            return None
        return parsed if isinstance(parsed, dict) else None

    @staticmethod
    def take(document: dict, keys: tuple, consumed: set):
        for key in keys:
            if key in document and document[key] not in (None, ""):
                consumed.add(key)
                return document[key]
        for key in keys:
            if key in document:
                consumed.add(key)
        return None

    @staticmethod
    def truthy(value) -> bool:
        if isinstance(value, str):
            return value.strip().casefold() in ("1", "true", "yes", "y", "on", "urgent", "high")
        return bool(value)

    @staticmethod
    def leftovers(document: dict, consumed: set) -> dict:
        return {k: v for k, v in document.items() if k not in consumed and v not in (None, "", [], {})}

    @staticmethod
    def language_code(code: str) -> str:
        return code if "-" in code else f"{code.lower()}-GB"

    @staticmethod
    def prettify(name: str) -> str:
        spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name)  # assignedBy -> assigned By
        return re.sub(r"[_\-]+", " ", spaced).strip().title()

    ####################################################################################################
    # USERS: identity first, so everything else can resolve Auxilium 1 user UUIDs
    def resolve_user(self, value) -> str | None:
        """An Auxilium 1 user UUID or email address -> the Auxilium|3 user ID it migrates to."""
        if value is None:
            return None
        text = str(value).strip()
        if text.lower() in self.user_id_map:
            return self.user_id_map[text.lower()]
        return self.user_id_by_email.get(text.casefold())

    def plan_user_identities(self) -> None:
        self.user_id_map = {}
        self.user_id_by_email = {}
        self.user_email = {}
        self.users_merged_into_existing = {}
        # accounts left by an earlier run of this migration (their IDs are Auxilium 1 user UUIDs) aren't "existing" accounts - with --replace they're about to be deleted and re-created
        existing_by_email = {
            email: target_id for email, target_id in self.state["userIdsByEmailAddress"].items()
            if target_id not in self.data["users"]
        }
        seen_emails = {}

        users = sorted(self.data["users"].items(), key=lambda kv: (kv[1].get("creationTimestamp") or "", kv[0]))
        for user_id, user in users:
            email = (user.get("emailAddress") or "").strip() or None
            key = email.casefold() if email else None

            if key and key in existing_by_email and existing_by_email[key] != user_id:
                # someone already in Auxilium|3 (typically the administrator created by initialise-instance)
                target_id = existing_by_email[key]
                self.user_id_map[user_id] = target_id
                self.users_merged_into_existing[user_id] = target_id
                self.warn(
                    "user-matched-existing", user_id,
                    f"{email} already exists in Auxilium|3 ({target_id}); this Auxilium 1 user's cases, properties "
                    f"and files are attached to that account instead of creating a second one",
                )
                continue

            self.user_id_map[user_id] = user_id
            if key and key in seen_emails:
                self.warn(
                    "duplicate-email-address", user_id,
                    f"{email} is also used by {seen_emails[key]} (older account, which keeps it). This account is "
                    f"migrated without an email address and with login disabled - merge the two in Auxilium|3",
                )
                email = None
            elif key:
                seen_emails[key] = user_id
                self.user_id_by_email[key] = user_id
            self.user_email[user_id] = email

    def parse_address(self, raw, subject: str) -> dict:
        address = {k: None for k in ("address_line_1", "address_line_2", "town", "county", "postcode", "country")}
        if raw in (None, ""):
            return address

        document = self.parse_json_document(raw)
        if document is not None:
            consumed = set()
            address["address_line_1"] = self.take(document, ("addressLine1", "address_line_1", "line1", "street", "houseNumberAndStreet"), consumed)
            address["address_line_2"] = self.take(document, ("addressLine2", "address_line_2", "line2"), consumed)
            address["town"] = self.take(document, ("town", "city", "townCity", "locality"), consumed)
            address["county"] = self.take(document, ("county", "region", "state"), consumed)
            address["postcode"] = self.take(document, ("postcode", "postCode", "post_code", "zip"), consumed)
            address["country"] = self.take(document, ("country",), consumed)
            rest = self.leftovers(document, consumed)
            if rest:
                extra = ", ".join(str(v) for v in rest.values())
                address["address_line_2"] = ", ".join(p for p in (address["address_line_2"], extra) if p)
            return {k: (str(v).strip() if v not in (None, "") else None) for k, v in address.items()}

        # free text: pull out a UK postcode, then "line 1[, line 2...], town"
        text = str(raw)
        matches = list(UK_POSTCODE.finditer(text))
        if matches:
            match = matches[-1]
            address["postcode"] = f"{match.group(1).upper()} {match.group(2).upper()}"
            text = text[:match.start()] + text[match.end():]
        parts = [p.strip() for p in re.split(r"[\r\n,]+", text) if p.strip()]
        if len(parts) == 1:
            address["address_line_1"] = parts[0]
        elif len(parts) == 2:
            address["address_line_1"], address["town"] = parts
        elif len(parts) > 2:
            address["address_line_1"] = parts[0]
            address["address_line_2"] = ", ".join(parts[1:-1])
            address["town"] = parts[-1]
        if not address["postcode"]:
            self.warn("address-without-postcode", subject, "no UK postcode found in the home address; stored as text only")
        return address

    def plan_users(self) -> None:
        for user_id, user in self.data["users"].items():
            v3_id = self.user_id_map[user_id]
            merged = user_id in self.users_merged_into_existing

            if not merged:
                self.tables["user__users"].append(self.user_row(user_id, user))

            self.plan_properties("user", v3_id, user)
            self.plan_wemwbs(user_id, v3_id, user)
            self.plan_files("user", v3_id, user)

            for collection, label in (("messages", "message"), ("timeline", "timeline note"), ("todo", "to-do"), ("assignmentRecords", "assignment record")):
                for pointer_id, pointer in (user.get(collection) or {}).items():
                    self.not_migrated("userLevelRecordsWithNoAuxilium3Equivalent", {
                        "userUuid": user_id, "dataUuid": pointer_id, "kind": label, "dataType": pointer.get("dataType"),
                    })

            if user.get("notificationPreferences") not in (None, "", "{}", "[]"):
                self.not_migrated("notificationPreferences", {"userUuid": user_id, "value": user["notificationPreferences"]})

    def user_row(self, user_id: str, user: dict) -> dict:
        flags = self.mapping.role_flags(user.get("accountType"))

        full_name = (user.get("fullName") or "").strip()
        if not full_name:
            full_name = "Unknown (migrated from Auxilium 1)"
            self.warn("missing-full-name", user_id, "no name in Auxilium 1; given a placeholder")

        language = user.get("languagePreference")
        if language not in SUPPORTED_LANGUAGES:
            if language is not None:
                self.warn("unsupported-language", user_id, f"language preference {language!r} isn't supported; set to en-GB")
            language = "en-GB"

        password_hash = user.get("password") or None
        if password_hash and not password_hash.startswith(SUPPORTED_PASSWORD_HASH_PREFIXES):
            self.warn(
                "unsupported-password-hash", user_id,
                "password hash isn't bcrypt or Argon2, which the API can't verify; cleared, so this person needs a password reset",
            )
            password_hash = None

        email = self.user_email.get(user_id)
        address = self.parse_address(user.get("fullAddress"), user_id)
        phone = user.get("telephoneNumber")

        return {
            "id": user_id,
            "created_at_utc": self.utc(user.get("creationTimestamp"), user_id) or self.now,
            "last_updated_at_utc": None,
            "email_address": email,
            "password_hash": password_hash,
            "full_name": full_name,
            "language_preference": language,
            "telephone_number": phone.strip() if isinstance(phone, str) and phone.strip() else None,
            "date_of_birth": self.parse_date(user.get("dateOfBirth"), user_id),
            **address,
            "has_email_address_been_verified": int(bool(email) and self.mapping.mark_email_addresses_verified),
            "allow_login": int(bool(user.get("active")) and email is not None and (flags is None or flags.allow_login)),
            "must_change_password": int(bool(password_hash) and self.mapping.must_change_password),
            "is_administrator": int(bool(flags and flags.is_administrator)),
            "is_case_worker": int(bool(flags and flags.is_case_worker)),
            "is_case_worker_manager": int(bool(flags and flags.is_case_worker_manager)),
            "totp_enabled": 0,
            "deletion_requested": 0,
            "concurrency_stamp": str(uuid.uuid4()),
        }

    def plan_wemwbs(self, user_id: str, v3_user_id: str, user: dict) -> None:
        for assessment in user.get("wemwbs") or []:
            row = {
                "id": assessment["@id"],
                "created_at_utc": self.utc(assessment.get("@creationTimestamp"), assessment["@id"]) or self.now,
                "created_by_user_id": v3_user_id,
                "user_id": v3_user_id,
            }
            problems = []
            for key, column in WEMWBS_COLUMNS.items():
                score = assessment.get(key)
                if not isinstance(score, int) or not 1 <= score <= 5:
                    problems.append(f"{key}={score!r}")
                row[column] = score
            if problems:
                self.not_migrated("invalidWemwbsAssessments", {
                    "userUuid": user_id, "dataUuid": assessment["@id"], "problems": problems,
                })
                continue
            self.tables["user__wemwbs_assessments"].append(row)

    ####################################################################################################
    # ENUMERATORS
    def plan_enumerators(self) -> None:
        self.enum_value_ids: dict[str, dict[str, str]] = {}
        existing_enumerators = self.state["enumeratorIdsByCanonicalName"]
        existing_values = self.state["enumeratorValueIdsByEnumerator"]
        existing_enumerator_translations = set(self.state["enumeratorTranslationKeys"])
        existing_value_translations = set(self.state["enumeratorValueTranslationKeys"])
        actor = self.state["migrationActorUserId"]

        for name, options in self.data["enumeratorDefinitions"].items():
            own_id = UUIDUtilities.for_migrated(DatabaseObjectType.Enumerator, name)
            enum_id = existing_enumerators.get(name, own_id)
            ours = enum_id == own_id
            if not ours:
                self.warn("enumerator-reused", name, f"an enumerator called {name} already exists in Auxilium|3; its values are reused/extended")
            else:
                self.tables["enumerator__enumerators"].append({
                    "id": enum_id,
                    "created_at_utc": self.now,
                    "created_by_user_id": actor,
                    "scope": DataEnumeratorScope.ADDITIONAL_PROPERTY.value,
                    "canonical_name": name,
                    "description": "Migrated from Auxilium 1.",
                    "is_active": 1,
                })
            if ours or f"{enum_id}|en-GB" not in existing_enumerator_translations:
                self.tables["enumerator__enumerator_translations"].append({
                    "id": UUIDUtilities.for_migrated(DatabaseObjectType.Enumerator_Translation, name, "en-GB"),
                    "created_at_utc": self.now,
                    "created_by_user_id": actor,
                    "data_enumerator_id": enum_id,
                    "language_code": "en-GB",
                    "translation": self.prettify(name),
                })

            self.enum_value_ids[name] = {}
            if not isinstance(options, dict):
                self.not_migrated("malformedEnumeratorDefinitions", {"enumerator": name, "definition": options})
                continue

            existing_for_enum = existing_values.get(enum_id, {})
            sort_order = len(existing_for_enum)
            for option_name, translations in options.items():
                own_value_id = UUIDUtilities.for_migrated(DatabaseObjectType.Enumerator_Value, name, option_name)
                value_id = existing_for_enum.get(option_name, own_value_id)
                value_ours = value_id == own_value_id
                self.enum_value_ids[name][option_name] = value_id

                if value_ours:
                    self.tables["enumerator__enumerator_values"].append({
                        "id": value_id,
                        "created_at_utc": self.now,
                        "created_by_user_id": actor,
                        "enum_type_id": enum_id,
                        "canonical_name": option_name,
                        "is_active": 1,
                        "sort_order": sort_order,
                        "colour_hex": "#000000",
                    })
                    sort_order += 1

                if not isinstance(translations, dict):
                    translations = {"en": str(translations)} if translations not in (None, "") else {}
                for language_code, translation in translations.items():
                    if translation in (None, ""):
                        continue
                    language_code = self.language_code(language_code)
                    if not value_ours and f"{value_id}|{language_code}" in existing_value_translations:
                        continue
                    self.tables["enumerator__enumerator_value_translations"].append({
                        "id": UUIDUtilities.for_migrated(DatabaseObjectType.Enumerator_ValueTranslation, name, option_name, language_code),
                        "created_at_utc": self.now,
                        "created_by_user_id": actor,
                        "data_enumerator_value_id": value_id,
                        "language_code": language_code,
                        "translation": translation,
                    })

    ####################################################################################################
    # ADDITIONAL PROPERTIES (users and cases)
    def plan_properties(self, subject: str, v3_id: str, entity: dict, extra: list[dict] | None = None) -> None:
        table = f"{subject}__additional_properties"
        owner_column = f"{subject}_id"
        object_type = DatabaseObjectType.User_AdditionalProperty if subject == "user" else DatabaseObjectType.Case_AdditionalProperty

        def add(row_id: str, created, data_type: str, content: str, content_type: AdditionalPropertyContentType):
            self.tables[table].append({
                "id": row_id,
                "created_at_utc": self.utc(created, row_id) or self.now,
                "created_by_user_id": None,
                owner_column: v3_id,
                "display_name": self.mapping.property_label(data_type),
                "content": content,
                "content_type": content_type.value,
            })

        for data_type, values in list((entity.get("additionalProperties") or {}).items()) + [(e["dataType"], [e]) for e in extra or []]:
            for value in values:
                content = self.as_text(value.get("value")).strip()
                if not content:
                    continue
                add(value.get("@id") or UUIDUtilities.for_migrated(object_type, v3_id, data_type), value.get("@creationTimestamp"),
                    data_type, content, AdditionalPropertyContentType.PLAIN_TEXT)

        for data_type, values in (entity.get("dataEnumerators") or {}).items():
            for value in values:
                enum_name, option = value.get("type"), value.get("value")
                if option in (None, ""):
                    continue
                value_id = self.enum_value_ids.get(enum_name, {}).get(option)
                if value_id is None:
                    # keep the information rather than lose it: store the raw option as text
                    self.warn(
                        "unresolved-enumerator-value", value["@id"],
                        f"{data_type}: {enum_name}={option!r} isn't defined in Auxilium 1's enum_definitions; stored as text",
                    )
                    add(value["@id"], value.get("@creationTimestamp"), data_type, str(option), AdditionalPropertyContentType.PLAIN_TEXT)
                    continue
                add(value["@id"], value.get("@creationTimestamp"), data_type, value_id,
                    AdditionalPropertyContentType.DATA_ENUMERATOR_VALUE_REFERENCE)

    ####################################################################################################
    # FILES (users and cases)
    def plan_files(self, subject: str, v3_id: str, entity: dict) -> None:
        table = f"{subject}__files"
        owner_column = f"{subject}_id"

        for pointer_id, pointer in (entity.get("files") or {}).items():
            if pointer.get("decryptionFailed"):
                self.not_migrated("unreadableFiles", {"dataUuid": pointer_id, "problem": "could not be decrypted"})
                continue
            try:
                content = self.grab_bytes_from_data_location_automatically(pointer)
            except (OSError, RuntimeError, ValueError) as e:
                self.not_migrated("unreadableFiles", {"dataUuid": pointer_id, "problem": str(e)})
                continue

            # files stored with a MIME/filename header (see FileHeader) tell us their original name
            header = {}
            if pointer.get("dataLocation") == DataLocation.LOCAL_FILE.value:
                header = read_metadata(self.decrypted_file_path(pointer["dataAccess"]))

            is_email = pointer.get("objectSchema") == ObjectSchema.RFC822.value
            content_type = (pointer.get("mimeType") or header.get("mimeType")
                            or ("message/rfc822" if is_email else "application/octet-stream"))
            extension = ".eml" if is_email else (mimetypes.guess_extension(content_type.split(";")[0].strip()) or ".bin")
            label = self.mapping.property_label(pointer.get("dataType") or "File")
            dated = (pointer.get("documentDate") or pointer.get("creationTimestamp") or "")[:10]
            if pointer.get("parentDataUuid"):
                label = f"{label} (attachment)"
            adopted_via = pointer.get("adoptedVia")
            if adopted_via == RelationType.SENDER.value:
                label = f"{label} sent by this person"
            elif adopted_via == RelationType.RECIPIENT.value:
                label = f"{label} sent to this person"
            sha256 = hashlib.sha256(content).hexdigest()

            lfs_file_name = f"{pointer_id}.bin"
            prefix = self.configuration.aux3_lfs_path_prefix
            if prefix is None:
                self.fatal.append("AUX_3_LFS_PATH_PREFIX isn't set, but there are files to migrate. Set it to the "
                                  "API's FileSystem.RootStorageDirectories.AuxLFS directory.")
                prefix = "<AUX_3_LFS_PATH_PREFIX>"

            self.tables[table].append({
                "id": pointer_id,
                "created_at_utc": self.utc(pointer.get("creationTimestamp"), pointer_id) or self.now,
                "created_by_user_id": None,
                owner_column: v3_id,
                "filename": header.get("fileName") or (f"{label} {dated}{extension}" if dated else f"{label}{extension}"),
                "content_type": content_type,
                "size": len(content),
                "hash": sha256,
                "lfs_path": f"{prefix}/{lfs_file_name}",
                "description": label,
            })
            self.lfs_files.append({
                "fileName": lfs_file_name,
                "sha256": sha256,
                "size": len(content),
                "source": {k: pointer.get(k) for k in ("dataLocation", "dataAccess", "dataAccessEncoding")},
            })

    ####################################################################################################
    # CASES
    def plan_cases(self) -> None:
        actor = self.state["migrationActorUserId"]

        for case_id, case in self.data["cases"].items():
            status = self.mapping.case_status(case.get("status")) or CaseStatus.OPEN
            sensitivity = self.mapping.case_sensitivity(case.get("sensitivity")) or CaseSensitivity.CONFIDENTIAL
            sources = case.get("@rootFieldSources") or {}

            title = (case.get("caseTitle") or "").strip()
            if not title:
                title = "Untitled case (migrated from Auxilium 1)"
                self.warn("missing-case-title", case_id, "no title in Auxilium 1; given a placeholder")

            description = case.get("caseDescription")
            brief = case.get("caseBriefDescription")
            extra_properties = []
            if not description and brief:
                description = brief  # the brief description becomes the description rather than appearing twice
            elif brief:
                extra_properties.append({"dataType": DataType.BRIEF_DESCRIPTION.value, "value": brief, **(sources.get("caseBriefDescription") or {})})
            if case.get("caseReferrer"):
                extra_properties.append({"dataType": DataType.CASE_REFERRER.value, "value": case["caseReferrer"], **(sources.get("caseReferrer") or {})})

            self.tables["case__cases"].append({
                "id": case_id,
                "created_at_utc": self.utc(case.get("creationTimestamp"), case_id) or self.now,
                "last_updated_at_utc": self.utc(case.get("lastUpdateTimestamp"), case_id),
                "title": title,
                "description": self.as_text(description),
                "status": status.value,
                "sensitivity": sensitivity.value,
                "concurrency_stamp": str(uuid.uuid4()),
            })

            self.plan_properties("case", case_id, case, extra_properties)
            self.plan_case_access(case_id, case, actor)
            self.plan_files("case", case_id, case)
            self.plan_messages(case_id, case, actor)
            self.plan_timeline(case_id, case)
            self.plan_assignment_records(case_id, case)
            self.plan_todos(case_id, case)

            if case.get("wemwbs"):
                self.not_migrated("caseLevelWemwbs", {"caseUuid": case_id, "count": len(case["wemwbs"])})

    def plan_case_access(self, case_id: str, case: dict, actor: str) -> None:
        granted = {CaseAccessRole.CLIENT: set(), CaseAccessRole.WORKER: set()}
        for relation in case.get("userRelations") or []:
            self.flag_case_relation(case_id, case, relation)
            role = self.mapping.case_user_relation(relation["relationType"])
            if role is None:
                continue
            if role == CaseAccessRole.IGNORE:
                self.not_migrated("ignoredCaseRelations", {"caseUuid": case_id, **relation})
                continue

            v3_user_id = self.user_id_map.get(relation["userUuid"])
            if v3_user_id is None or v3_user_id in granted[role]:
                continue
            granted[role].add(v3_user_id)

            table, object_type = (
                ("case__clients", DatabaseObjectType.Case_Client) if role == CaseAccessRole.CLIENT
                else ("case__workers", DatabaseObjectType.Case_Worker)
            )
            self.tables[table].append({
                "id": UUIDUtilities.for_migrated(object_type, case_id, v3_user_id),
                "created_at_utc": self.utc(case.get("creationTimestamp"), case_id) or self.now,
                "created_by_user_id": actor,
                "case_id": case_id,
                "user_id": v3_user_id,
            })

        if not granted[CaseAccessRole.CLIENT]:
            self.warn("case-without-client", case_id, "no client relation in Auxilium 1")

    def flag_case_relation(self, case_id: str, case: dict, relation: dict) -> None:
        label = self.mapping.case_user_relation_label(relation["relationType"])
        if label is None:
            return
        user_uuid = relation["userUuid"]
        v3_user_id = self.user_id_map.get(user_uuid)
        user = self.data["users"].get(user_uuid) or {}
        full_name = (user.get("fullName") or "").strip() or "Unknown"
        email = self.user_email.get(user_uuid) or (user.get("emailAddress") or "").strip() or None

        property_id = UUIDUtilities.for_migrated(DatabaseObjectType.Case_AdditionalProperty, case_id, relation["relationType"], user_uuid)
        if any(row["id"] == property_id for row in self.tables["case__additional_properties"]):
            return  # same relation recorded twice in Auxilium 1
        self.tables["case__additional_properties"].append({
            "id": property_id,
            "created_at_utc": self.utc(case.get("creationTimestamp"), case_id) or self.now,
            "created_by_user_id": None,
            "case_id": case_id,
            "display_name": label,
            "content": f"{full_name} ({email})" if email else full_name,
            "content_type": AdditionalPropertyContentType.PLAIN_TEXT.value,
        })

        role = self.mapping.case_user_relation(relation["relationType"])
        self.flagged_case_relations.append({
            "label": label,
            "relationType": relation["relationType"],
            "caseUuid": case_id,
            "caseTitle": (case.get("caseTitle") or "").strip(),
            "userUuid": user_uuid,
            "auxilium3UserId": v3_user_id,
            "fullName": full_name,
            "emailAddress": email,
            "accountType": user.get("accountType"),
            "caseAccessGranted": role.value if role else None,
        })

    def plan_messages(self, case_id: str, case: dict, actor: str) -> None:
        for pointer_id, pointer in (case.get("messages") or {}).items():
            raw = pointer.get("dataAccess")
            document = self.parse_json_document(raw)
            consumed = set()
            if document is None:
                document, consumed = {"content": raw}, {"content"}

            subject = self.take(document, MESSAGE_SUBJECT_KEYS, consumed)
            body = self.take(document, MESSAGE_BODY_KEYS, consumed)
            urgent = self.take(document, MESSAGE_URGENT_KEYS, consumed)
            sent_at = self.take(document, TIMESTAMP_KEYS, consumed)
            sender_hint = self.take(document, MESSAGE_SENDER_KEYS, consumed)

            sender = None
            for relation in pointer.get("relations") or []:
                if relation["relationType"] == RelationType.SENDER.value and relation["otherKind"] == "user":
                    sender = self.user_id_map.get(relation["otherUuid"])
                    break
            if sender is None and sender_hint is not None:
                if isinstance(sender_hint, dict):
                    sender_hint = sender_hint.get("uuid") or sender_hint.get("id") or sender_hint.get("email")
                sender = self.resolve_user(sender_hint)
            if sender is None:
                sender = actor
                self.warn("message-without-sender", pointer_id, "no sender recorded in Auxilium 1; attributed to the migration administrator")

            rest = self.leftovers(document, consumed)
            if rest:
                self.not_migrated("messageFieldsWithNoAuxilium3Column", {"dataUuid": pointer_id, "fields": rest})
            recipients = [r for r in pointer.get("relations") or [] if r["relationType"] == RelationType.RECIPIENT.value]
            if recipients:
                self.not_migrated("messageRecipients", {"dataUuid": pointer_id, "recipients": [r["otherUuid"] for r in recipients]})

            self.tables["case__messages"].append({
                "id": pointer_id,
                "created_at_utc": self.utc(sent_at, pointer_id) or self.utc(pointer.get("creationTimestamp"), pointer_id) or self.now,
                "created_by_user_id": sender,
                "case_id": case_id,
                "sender_user_id": sender,
                "subject": self.as_text(subject).strip() or "(no subject)",
                "content": self.as_text(body),
                "is_urgent": int(self.truthy(urgent)) if urgent is not None else 0,
            })

    def plan_timeline(self, case_id: str, case: dict) -> None:
        for pointer_id, pointer in (case.get("timeline") or {}).items():
            raw = pointer.get("dataAccess")
            document = self.parse_json_document(raw)
            consumed = set()
            if document is None:
                document, consumed = {"description": raw}, {"description"}

            title = self.as_text(self.take(document, TIMELINE_TITLE_KEYS, consumed)).strip()
            description = self.take(document, TIMELINE_DESCRIPTION_KEYS, consumed)
            occurred = self.take(document, TIMESTAMP_KEYS, consumed)
            author = self.resolve_user(self.take(document, AUTHOR_KEYS, consumed))

            rest = self.leftovers(document, consumed)
            if rest:
                self.not_migrated("timelineFieldsWithNoAuxilium3Column", {"dataUuid": pointer_id, "fields": rest})

            created = self.utc(pointer.get("creationTimestamp"), pointer_id) or self.now
            self.tables["case__timeline"].append({
                "id": pointer_id,
                "created_at_utc": created,
                "created_by_user_id": author,
                "case_id": case_id,
                "entry_type": CaseTimelineEntryType.NOTE_USER.value,
                "occurred_at_utc": self.utc(occurred, pointer_id) or created,
                "title": title or (self.as_text(description).strip()[:80] or "Note"),
                "description": self.as_text(description),  # NOT NULL in Auxilium|3
            })

    def describe_value(self, value) -> str:
        if isinstance(value, str):
            user_id = self.resolve_user(value)
            if user_id and user_id in self.user_names:
                return f"{self.user_names[user_id]} ({value})"
            return value
        if isinstance(value, list):
            return ", ".join(self.describe_value(v) for v in value)
        return self.as_text(value)

    def plan_assignment_records(self, case_id: str, case: dict) -> None:
        # Auxilium|3 has no assignment history table; keep the history as system notes on the timeline
        for pointer_id, pointer in (case.get("assignmentRecords") or {}).items():
            raw = pointer.get("dataAccess")
            document = self.parse_json_document(raw) or {"record": raw}
            consumed = set()
            occurred = self.take(document, TIMESTAMP_KEYS, consumed)
            details = "\n".join(f"{self.prettify(k)}: {self.describe_value(v)}" for k, v in self.leftovers(document, consumed).items())

            created = self.utc(pointer.get("creationTimestamp"), pointer_id) or self.now
            self.tables["case__timeline"].append({
                "id": pointer_id,
                "created_at_utc": created,
                "created_by_user_id": None,
                "case_id": case_id,
                "entry_type": CaseTimelineEntryType.NOTE_SYSTEM.value,
                "occurred_at_utc": self.utc(occurred, pointer_id) or created,
                "title": "Case assignment (Auxilium 1)",
                "description": details,
            })

    def plan_todos(self, case_id: str, case: dict) -> None:
        for pointer_id, pointer in (case.get("todo") or {}).items():
            raw = pointer.get("dataAccess")
            document = self.parse_json_document(raw)
            consumed = set()
            if document is None:
                document, consumed = {"summary": raw}, {"summary"}

            summary = self.as_text(self.take(document, TODO_SUMMARY_KEYS, consumed)).strip()
            description = self.as_text(self.take(document, TODO_DESCRIPTION_KEYS, consumed))
            raw_status = self.take(document, TODO_STATUS_KEYS, consumed)
            completed_flag = self.take(document, TODO_COMPLETED_KEYS, consumed)
            due = self.take(document, TODO_DUE_KEYS, consumed)
            assignee = self.resolve_user(self.take(document, TODO_ASSIGNEE_KEYS, consumed))
            priority = self.mapping.todo_priority(self.take(document, TODO_PRIORITY_KEYS, consumed))
            completed_at = self.take(document, TODO_COMPLETED_AT_KEYS, consumed)
            completed_by = self.resolve_user(self.take(document, TODO_COMPLETED_BY_KEYS, consumed))

            if completed_flag is not None and self.truthy(completed_flag):
                status = TodoStatus.COMPLETED
            else:
                status = self.mapping.todo_status(raw_status if not isinstance(raw_status, bool) else None)

            rest = self.leftovers(document, consumed)
            if rest:
                self.not_migrated("todoFieldsWithNoAuxilium3Column", {"dataUuid": pointer_id, "fields": rest})

            completed = status == TodoStatus.COMPLETED
            self.tables["case__todos"].append({
                "id": pointer_id,
                "created_at_utc": self.utc(pointer.get("creationTimestamp"), pointer_id) or self.now,
                "created_by_user_id": None,
                "case_id": case_id,
                "summary": summary or (description.strip()[:80] or "To-do"),
                "description": description,
                "status": (status or TodoStatus.NEEDS_ACTION).value,
                "priority": priority.value if priority else "Medium",
                "due_date_utc": self.utc(due, pointer_id),
                "assigned_to_user_id": assignee,
                "completed_at_utc": self.utc(completed_at, pointer_id) if completed else None,
                "completed_by_user_id": completed_by if completed else None,
            })

    ####################################################################################################
    # CHECKS + OUTPUT
    def check_rows(self) -> None:
        for table, rows in self.tables.items():
            expected = set(TARGET_TABLES[table])
            for row in rows:
                if set(row) != expected:
                    raise PlanError(
                        f"internal error: a planned {table} row has columns {sorted(set(row) ^ expected)} out of step "
                        f"with target_schema.py"
                    )
            ids = [row["id"] for row in rows]
            if len(ids) != len(set(ids)):
                duplicates = sorted({i for i in ids if ids.count(i) > 1})
                raise PlanError(f"internal error: duplicate {table} IDs planned: {duplicates[:5]}")

        not_null = self.state.get("notNullColumns") or {}
        nulls = {}
        for table, rows in self.tables.items():
            for column in not_null.get(table, []):
                count = sum(1 for row in rows if row[column] is None)
                if count:
                    nulls[f"{table}.{column}"] = count
        if nulls:
            raise PlanError(
                "The plan would put NULL into columns that are NOT NULL in the target (nothing has been written): "
                + ", ".join(f"{column} ({count} rows)" for column, count in nulls.items())
                + ". The Auxilium|3 schema has changed - step_5_build_plan.py needs a value for these."
            )

        all_ids = {}
        for table, rows in self.tables.items():
            for row in rows:
                if row["id"] in all_ids:
                    self.warn("id-reused-across-tables", row["id"], f"used in both {all_ids[row['id']]} and {table}")
                all_ids[row["id"]] = table

    def go(self) -> None:
        self.data = self.read_cache_file(target=DumpFile.AUX_1_TO_3_STEP_3_PROMOTE)
        self.state = self.read_cache_file(target=DumpFile.AUX_1_TO_3_STEP_4_TARGET_STATE)
        if self.state["database"] != self.configuration.target.database:
            raise PlanError(
                f"The cached target state is for {self.state['database']}, not {self.configuration.target.database}; "
                f"re-run from the preflight stage."
            )
        self.now = self.utc_now_mysql_datetime()

        self.plan_user_identities()
        self.user_names = {
            self.user_id_map[user_id]: (user.get("fullName") or "").strip()
            for user_id, user in self.data["users"].items()
        }
        self.plan_enumerators()
        self.plan_users()
        self.plan_cases()

        if self.mapping.missing:
            self.fatal.insert(0, self.mapping.describe_missing())

        unmigrated_upstream = self.data.get("unmigrated") or {}
        report = {
            "generatedAtUtc": self.now,
            "source": self.configuration.source.describe(),
            "target": self.configuration.target.describe(),
            "rowCounts": {table: len(rows) for table, rows in self.tables.items()},
            "lfsFileCount": len(self.lfs_files),
            "lfsBytes": sum(f["size"] for f in self.lfs_files),
            "usersMatchedToExistingAccounts": self.users_merged_into_existing,
            "flaggedCaseRelations": sorted(self.flagged_case_relations, key=lambda r: (r["label"], r["fullName"], r["caseTitle"])),
            "warningCounts": self._tally(w["category"] for w in self.warnings),
            "unmigratedCounts": {
                **{k: len(v) for k, v in self.unmigrated.items()},
                "historicalDataPointers": unmigrated_upstream.get("historicalDataPointers", 0),
                "orphanedDataPointers": len(unmigrated_upstream.get("orphanedDataPointers", [])),
                "unresolvedRelations": len(unmigrated_upstream.get("unresolvedRelations", [])),
                "unreadableDataPointers": len(unmigrated_upstream.get("unreadableDataPointers", [])),
            },
            "fatal": list(dict.fromkeys(self.fatal)),
            "warnings": self.warnings,
            "unmigrated": {**self.unmigrated, **{k: v for k, v in unmigrated_upstream.items() if k != "historicalDataPointers"}},
        }

        if not report["fatal"]:
            self.check_rows()

        self.write_to_cache_file(
            target=DumpFile.AUX_1_TO_3_STEP_5_PLAN,
            data={"tables": self.tables, "lfsFiles": self.lfs_files, "report": report},
        )

        if report["fatal"]:
            raise PlanError("\n\n".join(report["fatal"]))

        print(f"    planned {sum(report['rowCounts'].values())} rows and {len(self.lfs_files)} file(s); "
              f"{len(self.warnings)} warning(s)")

    @staticmethod
    def _tally(values) -> dict:
        tally = {}
        for value in values:
            tally[value] = tally.get(value, 0) + 1
        return dict(sorted(tally.items()))
