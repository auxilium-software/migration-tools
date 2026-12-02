import base64
import json

from common.auxilium1.common.decryption_manager import DecryptionManager
from common.auxilium1.enums.data_location import DataLocation
from common.auxilium1.enums.object_schema import ObjectSchema
from common.configuration import Configuration
from common.enums.database_target import DatabaseTarget
from common.enums.dump_file import DumpFile
from common.superclasses.migration_step import MigrationStep


# schemas whose content is arbitrary binary: decrypt to bytes, never through a text codec
BINARY_SCHEMAS = {
    ObjectSchema.FILE.value,
    ObjectSchema.IMAGE.value,
    ObjectSchema.AUDIO.value,
    ObjectSchema.VIDEO.value,
}


class Step1DbDump(MigrationStep):
    def __init__(self, configuration: Configuration):
        super().__init__(configuration)
        self.decryption_manager = DecryptionManager(
            encryption_key=configuration.aux1_encryption_key,
            encryption_algorithm=configuration.aux1_encryption_algorithm,
        )
        self.builder = {}

    @staticmethod
    def read_query_builder(column: str, as_name: str) -> str:
        # equivalent of BIN_TO_UUID({column}, 1) for servers without it (Auxilium 1 stored swapped UUIDs)
        return (
            f"LOWER(CONCAT("
            f"SUBSTR(HEX({column}), 9, 8), '-', "
            f"SUBSTR(HEX({column}), 5, 4), '-', "
            f"SUBSTR(HEX({column}), 1, 4), '-', "
            f"SUBSTR(HEX({column}), 17, 4), '-', "
            f"SUBSTR(HEX({column}), 21, 12)"
            f")) AS {as_name}"
        )

    def utf8ize(self, mixed):
        if isinstance(mixed, dict):
            return {k: self.utf8ize(v) for k, v in mixed.items()}
        if isinstance(mixed, list):
            return [self.utf8ize(v) for v in mixed]
        if isinstance(mixed, bytes):
            return mixed.decode("utf-8", errors="replace")
        if isinstance(mixed, str):
            return mixed.encode("utf-8", errors="replace").decode("utf-8", errors="replace")
        return mixed

    def safe_binary_to_string(self, data) -> tuple[str | None, str]:
        """Returns (value, encoding) where encoding is "text" or "base64"."""
        if isinstance(data, (bytes, bytearray)):
            if b"\x00" in data:
                return base64.b64encode(data).decode("ascii"), "base64"
            return self.utf8ize(bytes(data).decode("utf-8", errors="replace")), "text"
        if isinstance(data, str):
            if "\x00" in data:
                return base64.b64encode(data.encode("utf-8")).decode("ascii"), "base64"
            return self.utf8ize(data), "text"
        return data, "text"

    @staticmethod
    def _iso(value) -> str | None:
        return value.isoformat() if value is not None else None

    def go(self) -> None:
        db_users = self.read_from_database(
            DatabaseTarget.AUXILIUM_1,
            f"SELECT *, {self.read_query_builder('user_uuid', 'user_uuid_decoded')} FROM users;",
        )
        db_cases = self.read_from_database(
            DatabaseTarget.AUXILIUM_1,
            f"SELECT *, {self.read_query_builder('case_uuid', 'case_uuid_decoded')} FROM cases;",
        )
        db_data_pointers = self.read_from_database(
            DatabaseTarget.AUXILIUM_1,
            f"""
            SELECT
                *,
                {self.read_query_builder("data_uuid", "data_uuid_decoded")},
                {self.read_query_builder("previous_version_uuid", "previous_version_uuid_decoded")},
                {self.read_query_builder("owner_uuid", "owner_uuid_decoded")}
                FROM data_pointers;
            """,
        )
        db_relations = self.read_from_database(
            DatabaseTarget.AUXILIUM_1,
            f"""
            SELECT
                *,
                {self.read_query_builder("is_uuid", "is_uuid_decoded")},
                {self.read_query_builder("of_uuid", "of_uuid_decoded")}
                FROM relations;
            """,
        )
        db_enum_definitions = self.read_from_database(DatabaseTarget.AUXILIUM_1, "SELECT * FROM enum_definitions;")

        index_users = {}
        index_cases = {}
        index_relations = []
        index_data_pointers = {}
        index_enum_definitions = {}

        for user_details in db_users:
            index_users[user_details["user_uuid_decoded"]] = {
                "fullName":                 self.utf8ize(user_details["full_name"]),
                "emailAddress":             self.utf8ize(user_details["email_address"]),
                "password":                 self.utf8ize(user_details["password"]),
                "notificationPreferences":  self.utf8ize(user_details["notification_preferences"]),
                "accountType":              self.utf8ize(user_details["account_type"]),
                "active":                   user_details["active"],
                "creationTimestamp":        self._iso(user_details["creation_timestamp"]),
            }
        for case_details in db_cases:
            index_cases[case_details["case_uuid_decoded"]] = {
                "caseTitle":            self.utf8ize(case_details["case_title"]),
                "sensitivity":          self.utf8ize(case_details["sensitivity"]),
                "creationTimestamp":    self._iso(case_details["creation_timestamp"]),
                "lastUpdateTimestamp":  self._iso(case_details["last_update_timestamp"]),
                "status":               self.utf8ize(case_details["status"]),
            }
        for relation_details in db_relations:
            index_relations.append({
                "isUuid":       relation_details["is_uuid_decoded"],
                "relationType": self.utf8ize(relation_details["relation_type"]),
                "pointsTo":     relation_details["of_uuid_decoded"],
            })

        failed_decryptions = []
        for data_pointer_details in db_data_pointers:
            data_uuid = data_pointer_details["data_uuid_decoded"]
            data_location = data_pointer_details["data_location"]
            object_schema = self.utf8ize(data_pointer_details["object_schema"])

            encoding = "text"
            if data_location == DataLocation.LOCAL_FILE.value:
                data_access = self.utf8ize(data_pointer_details["data_access"])
            elif data_location == DataLocation.IN_DATABASE.value:
                try:
                    if object_schema in BINARY_SCHEMAS:
                        data_access = base64.b64encode(
                            self.decryption_manager.decrypt_bytes(data_pointer_details["data_access"])
                        ).decode("ascii")
                        encoding = "base64"
                    else:
                        data_access, encoding = self.safe_binary_to_string(
                            self.decryption_manager.decrypt(data_pointer_details["data_access"])
                        )
                except Exception as e:
                    failed_decryptions.append(f"{data_uuid}: {e}")
                    data_access = None
            else:
                raise Exception(f"DataLocation: {data_location} not found in DataLocation enum")

            index_data_pointers[data_uuid] = {
                "previousVersionUuid":  data_pointer_details["previous_version_uuid_decoded"],
                "historical":           data_pointer_details["historical"],
                "dataType":             self.utf8ize(data_pointer_details["data_type"]),
                "objectSchema":         object_schema,
                "mimeType":             self.utf8ize(data_pointer_details["mime_type"]),
                "flags":                self.utf8ize(data_pointer_details["flags"]),
                "objectSize":           data_pointer_details["object_size"],
                "dataLocation":         self.utf8ize(data_location),
                "dataAccess":           data_access,
                "dataAccessEncoding":   encoding,
                "decryptionFailed":     data_access is None and data_location == DataLocation.IN_DATABASE.value,
                "ownerUuid":            data_pointer_details["owner_uuid_decoded"],
                "documentDate":         self._iso(data_pointer_details["document_date"]),
                "creationTimestamp":    self._iso(data_pointer_details["creation_timestamp"]),
            }
        for enum_definition_details in db_enum_definitions:
            index_enum_definitions[enum_definition_details["enum_name"]] = json.loads(enum_definition_details["enum_json_object"])

        self.builder = {
            "users": index_users,
            "cases": index_cases,
            "relations": index_relations,
            "dataPointers": index_data_pointers,
            "enumeratorDefinitions": index_enum_definitions,
        }
        self.write_to_cache_file(target=DumpFile.AUX_1_TO_3_STEP_1_DB_DUMP, data=self.builder)

        print(
            f"    dumped {len(index_users)} users, {len(index_cases)} cases, {len(index_data_pointers)} data pointers, {len(index_relations)} relations, {len(index_enum_definitions)} enum definitions"
        )
        if failed_decryptions:
            print(f"    WARNING: {len(failed_decryptions)} in-database value(s) could not be decrypted (reported in the plan):")
            for failure in failed_decryptions[:20]:
                print(f"        {failure}")
