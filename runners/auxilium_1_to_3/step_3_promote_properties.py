import json

from common.auxilium1.enums.data_type import DataType
from common.auxilium1.enums.object_schema import ObjectSchema
from common.enums.dump_file import DumpFile
from common.superclasses.migration_step import MigrationStep


def _to_locale(data_pointer_id: str, data_pointer_details: dict, raw: str):
    return json.loads(raw)["value"].lower() + "-GB"

def _to_wemwbs(data_pointer_id: str, data_pointer_details: dict, raw: str):
    temp = {k: int(v) for k, v in json.loads(raw).items()}
    temp["@id"] = data_pointer_id
    temp["@creationTimestamp"] = data_pointer_details["creationTimestamp"]
    return temp

def _to_dict(data_pointer_id: str, data_pointer_details: dict, raw: str):
    temp = {
        k: v for k, v in json.loads(raw).items()
    }
    temp["@id"] = data_pointer_id
    temp["@type"] = "enum-json-v1"
    temp["@creationTimestamp"] = data_pointer_details["creationTimestamp"]
    return temp

TRANSFORMS = {
    DataType.LANGUAGE_PREFERENCE.value:         _to_locale,

    DataType.CASE_STUDY_CONSENT.value:          _to_dict,
    DataType.RESEARCH_CONTACT_CONSENT.value:    _to_dict,

    DataType.WEMWBS.value:                      _to_wemwbs,

    DataType.EMPLOYMENT_DETAILS.value:          _to_dict,
    DataType.MILITARY_SERVICE.value:            _to_dict,
    DataType.RELATIONSHIP_STATUS.value:         _to_dict,
    DataType.MILITARY_SERVICE_STATUS.value:     _to_dict,
    DataType.USER_TYPE.value:                   _to_dict,
    DataType.TIMEZONE_PREFERENCE.value:         _to_dict,
}

# first-class fields: always present at root, default None.
# enum-json data types are NOT here (-> dataEnumerators).
# WEMWBS is NOT here either (-> wemwbs list), since it can repeat per user.
USER_ROOT_FIELDS = {
    DataType.LANGUAGE_PREFERENCE.value: "languagePreference",
    DataType.HOME_ADDRESS.value: "fullAddress",
    DataType.PHONE_NUMBER.value: "telephoneNumber",
    DataType.DATE_OF_BIRTH.value: "dateOfBirth",
}

CASE_ROOT_FIELDS = {
    DataType.BRIEF_DESCRIPTION.value: "caseBriefDescription",
    DataType.CASE_DESCRIPTION.value:  "caseDescription",

    DataType.CASE_REFERRER.value: "caseReferrer",
}

# scalar "properties": promote to root fields / wemwbs / dataEnumerators / additionalProperties
SCALAR_SCHEMAS = {
    ObjectSchema.TEXT.value,
    ObjectSchema.TEXT_ISO_DATE.value,
    ObjectSchema.ENUM_JSON_V1.value,
    ObjectSchema.WEMWBS_JSON_V1.value,
}

# binary attachments -> entity["files"]
FILE_SCHEMAS = {
    ObjectSchema.FILE.value,
    ObjectSchema.IMAGE.value,
    ObjectSchema.AUDIO.value,
    ObjectSchema.VIDEO.value,
    ObjectSchema.RFC822.value,  # raw emails are kept losslessly as .eml attachments
}

# communications -> entity["messages"]
MESSAGE_SCHEMAS = {
    ObjectSchema.MESSAGE_JSON_V1.value,
    ObjectSchema.EMAIL_JSON_V1.value,
}

# timeline notes -> entity["timeline"]
TIMELINE_SCHEMAS = {
    ObjectSchema.TIMELINE_NOTE_JSON_V1.value,
}

TODO_SCHEMAS = {
    ObjectSchema.TODO_JSON_V1.value,
}
ASSIGNMENT_SCHEMAS = {
    ObjectSchema.ASSIGNMENT_RECORD_JSON_V1.value,
}


class Step3PromoteProperties(MigrationStep):
    def __init__(self, configuration):
        super().__init__(configuration)
        self.builder = {}
        self.problems = []

    def _resolve_inline(self, pointer_id: str, pointer_details: dict) -> bool:
        """Swaps dataAccess for the pointer's text content. Returns False (and reports) if it can't be read."""
        if pointer_details.get("decryptionFailed"):
            self.problems.append({"dataUuid": pointer_id, "problem": "in-database value could not be decrypted"})
            return False
        try:
            pointer_details["dataAccess"] = self.grab_data_from_data_location_automatically(
                data_location=pointer_details["dataLocation"],
                data_access=pointer_details["dataAccess"],
            )
        except (OSError, UnicodeDecodeError, RuntimeError) as e:
            self.problems.append({"dataUuid": pointer_id, "problem": f"content could not be read: {e}"})
            return False
        return True

    def _process(self, entity_id: str, entity: dict, root_fields: dict) -> None:
        # pop so dataPointers is gone from the entity once we're done
        data_pointers = entity.pop("dataPointers")

        additional = {}
        data_enumerators = {}
        wemwbs = []
        files = {}
        messages = {}
        timeline = {}
        todo = {}
        assignment_record = {}
        root_candidates = {}

        for pointer_id, pointer_details in data_pointers.items():
            schema = pointer_details["objectSchema"]
            data_type = pointer_details["dataType"]

            if schema in SCALAR_SCHEMAS:
                if not self._resolve_inline(pointer_id, pointer_details):
                    continue
                value = pointer_details["dataAccess"]

                transform = TRANSFORMS.get(data_type)
                if transform is not None:
                    try:
                        value = transform(pointer_id, pointer_details, value)
                    except (ValueError, KeyError, TypeError, AttributeError) as e:
                        self.problems.append({
                            "dataUuid": pointer_id, "ownerUuid": entity_id,
                            "problem": f"{data_type} value could not be decoded ({e}); kept as text",
                        })
                        transform = None

                if data_type == DataType.WEMWBS.value and transform is not None:
                    wemwbs.append(value)
                elif isinstance(value, dict) and value.get("@type") == "enum-json-v1":
                    data_enumerators.setdefault(data_type, []).append(value)
                elif data_type in root_fields:
                    root_candidates.setdefault(data_type, []).append({
                        "@id": pointer_id,
                        "@creationTimestamp": pointer_details["creationTimestamp"],
                        "value": value,
                    })
                else:
                    additional.setdefault(data_type, []).append({
                        "@id": pointer_id,
                        "@creationTimestamp": pointer_details["creationTimestamp"],
                        "value": value,
                    })

            elif schema in FILE_SCHEMAS:
                files[pointer_id] = pointer_details
            elif schema in MESSAGE_SCHEMAS:
                if self._resolve_inline(pointer_id, pointer_details):
                    messages[pointer_id] = pointer_details
            elif schema in TIMELINE_SCHEMAS:
                if self._resolve_inline(pointer_id, pointer_details):
                    timeline[pointer_id] = pointer_details
            elif schema in TODO_SCHEMAS:
                if self._resolve_inline(pointer_id, pointer_details):
                    todo[pointer_id] = pointer_details
            elif schema in ASSIGNMENT_SCHEMAS:
                if self._resolve_inline(pointer_id, pointer_details):
                    assignment_record[pointer_id] = pointer_details
            else:
                raise ValueError(
                    f"unhandled objectSchema {schema!r} on pointer {pointer_id!r} "
                    f"(dataType {data_type!r})"
                )

        # every first-class field exists, even if the source had no value.
        # If Auxilium 1 held more than one current value, the newest wins and the rest are kept as additional properties rather than dropped.
        sources = {}
        for data_type, field in root_fields.items():
            candidates = sorted(root_candidates.get(data_type, []), key=lambda c: c["@creationTimestamp"] or "")
            entity[field] = candidates[-1]["value"] if candidates else None
            sources[field] = {k: candidates[-1][k] for k in ("@id", "@creationTimestamp")} if candidates else None
            if len(candidates) > 1:
                additional.setdefault(data_type, []).extend(candidates[:-1])

        wemwbs.sort(key=lambda v: v["@creationTimestamp"] or "")
        for series in data_enumerators.values():
            series.sort(key=lambda v: v["@creationTimestamp"] or "")
        for series in additional.values():
            series.sort(key=lambda v: v["@creationTimestamp"] or "")

        entity["@rootFieldSources"] = sources
        entity["additionalProperties"] = additional
        entity["dataEnumerators"] = data_enumerators
        entity["wemwbs"] = wemwbs
        entity["files"] = files
        entity["messages"] = messages
        entity["timeline"] = timeline
        entity["todo"] = todo
        entity["assignmentRecords"] = assignment_record

    def go(self) -> None:
        live_data = self.read_cache_file(target=DumpFile.AUX_1_TO_3_STEP_2_INDEX)
        self.builder = {
            "users": live_data["users"],
            "cases": live_data["cases"],
            "enumeratorDefinitions": live_data["enumeratorDefinitions"],
            "unmigrated": live_data["unmigrated"],
        }

        for user_id, user_details in self.builder["users"].items():
            self._process(user_id, user_details, USER_ROOT_FIELDS)
        for case_id, case_details in self.builder["cases"].items():
            self._process(case_id, case_details, CASE_ROOT_FIELDS)

        self.builder["unmigrated"]["unreadableDataPointers"] = self.problems
        self.write_to_cache_file(target=DumpFile.AUX_1_TO_3_STEP_3_PROMOTE, data=self.builder)

        if self.problems:
            print(f"    WARNING: {len(self.problems)} data pointer(s) could not be read or decoded (see report)")
