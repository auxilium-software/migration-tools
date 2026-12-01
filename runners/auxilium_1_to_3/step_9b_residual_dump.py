import datetime
import json
import os

from common.enums.dump_file import DumpFile
from common.superclasses.migration_step import MigrationStep


USER_CONSUMED_KEYS = {
    "creationTimestamp",
    "emailAddress",
    "password",
    "fullName",
    "telephoneNumber",
    "dateOfBirth",
    "wemwbs",
}

CASE_CONSUMED_KEYS = {
    "creationTimestamp",
    "caseTitle",
    "caseDescription",
    "subjects",
    "representatives",
}

OUTPUT_PATH = "_dev_step9_residual.json"


class Step9bResidualDump(MigrationStep):
    def __init__(self):
        super().__init__()
        self.indexed_data = {}

    @staticmethod
    def _is_empty(value) -> bool:
        return value is None or value == "" or value == {} or value == []

    @staticmethod
    def _enum_option_index(enumerator_definitions: dict) -> dict:
        return {
            name: set(details.keys())
            for name, details in enumerator_definitions.items()
        }

    @classmethod
    def _residual_additional_properties(cls, additional: dict, enum_options: dict) -> dict:
        dropped = {}
        for key, value in (additional or {}).items():
            if isinstance(value, dict):
                if value.get("@type") != "enum-json-v1":
                    dropped[key] = {"reason": "non-enum dict @type", "value": value}
                    continue

                enum_name = value.get("type")
                enum_option = value.get("value")

                if enum_option is None:
                    dropped[key] = {"reason": "enum value is null", "value": value}
                elif enum_option not in enum_options.get(enum_name, set()):
                    dropped[key] = {
                        "reason": "unresolved enum ref",
                        "enum": enum_name,
                        "option": enum_option,
                    }
        return dropped

    def _residual_for_entity(self, entity: dict, consumed_keys: set, enum_options: dict) -> dict:
        residual = {}
        for key, value in entity.items():
            if key in consumed_keys:
                continue
            if key == "additionalProperties":
                dropped = self._residual_additional_properties(value, enum_options)
                if dropped:
                    residual["additionalProperties"] = dropped
                continue
            if self._is_empty(value):
                continue
            residual[key] = value
        return residual

    def go(self) -> None:
        self.indexed_data = self.read_cache_file(target=DumpFile.AUX_1_TO_3_STEP_3_PROMOTE)

        enum_options = self._enum_option_index(
            self.indexed_data.get("enumeratorDefinitions", {})
        )

        key_tally = {}

        users_residual = {}
        for user_id, user_data in self.indexed_data.get("users", {}).items():
            residual = self._residual_for_entity(user_data, USER_CONSUMED_KEYS, enum_options)
            if residual:
                users_residual[user_id] = residual
                for k in residual:
                    key_tally[f"user.{k}"] = key_tally.get(f"user.{k}", 0) + 1

        cases_residual = {}
        for case_id, case_data in self.indexed_data.get("cases", {}).items():
            residual = self._residual_for_entity(case_data, CASE_CONSUMED_KEYS, enum_options)
            if residual:
                cases_residual[case_id] = residual
                for k in residual:
                    key_tally[f"case.{k}"] = key_tally.get(f"case.{k}", 0) + 1

        communications = self.indexed_data.get("communications", {})

        report = {
            "summary": {
                "generatedAtUtc": datetime.datetime.utcnow().isoformat(),
                "userCount": len(self.indexed_data.get("users", {})),
                "usersWithResidual": len(users_residual),
                "caseCount": len(self.indexed_data.get("cases", {})),
                "casesWithResidual": len(cases_residual),
                "communicationsCount": len(communications),
                "residualKeyTally": dict(sorted(key_tally.items())),
            },
            "users": users_residual,
            "cases": cases_residual,
            "communications": communications,
        }

        self.write_to_cache_file(target=DumpFile.AUX_1_TO_3_STEP_9_DB_DUMP_REMNANTS, data=report)

        print(f"    residual dump written to {os.path.abspath(DumpFile.AUX_1_TO_3_STEP_9_DB_DUMP_REMNANTS)}")
        print(f"    users with residual: {len(users_residual)}/{report['summary']['userCount']}")
        print(f"    cases with residual: {len(cases_residual)}/{report['summary']['caseCount']}")
        print(f"    communications (untouched by step 9): {len(communications)}")
        if key_tally:
            print("    residual key tally:")
            for k, n in sorted(key_tally.items()):
                print(f"        {k}: {n}")
