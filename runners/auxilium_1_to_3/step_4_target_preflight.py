from common.auxilium3.target_schema import TARGET_TABLES
from common.enums.database_target import DatabaseTarget
from common.enums.dump_file import DumpFile
from common.superclasses.migration_step import MigrationStep


class PreflightError(Exception):
    pass


class Step4TargetPreflight(MigrationStep):
    def _check_schema(self) -> None:
        database = self.configuration.target.database
        rows = self.read_from_database(
            DatabaseTarget.AUXILIUM_3,
            "SELECT TABLE_NAME, COLUMN_NAME, IS_NULLABLE, COLUMN_DEFAULT FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = %s",
            (database,),
        )
        present: dict[str, set[str]] = {}
        self.not_null_columns: dict[str, list[str]] = {}
        for row in rows:
            present.setdefault(row["TABLE_NAME"], set()).add(row["COLUMN_NAME"])
            if row["IS_NULLABLE"] == "NO":
                self.not_null_columns.setdefault(row["TABLE_NAME"], []).append(row["COLUMN_NAME"])

        problems = []
        for table, columns in TARGET_TABLES.items():
            if table not in present:
                problems.append(f"table {table} is missing")
                continue
            missing = [c for c in columns if c not in present[table]]
            if missing:
                problems.append(f"{table} is missing column(s): {', '.join(missing)}")

        if problems:
            raise PreflightError(
                f"The target database {database} doesn't match the Auxilium|3 schema this tool writes:\n    "
                + "\n    ".join(problems)
                + "\nApply the latest EF Core migrations to it (dotnet ef database update from the admin tools project) and check migration-tools is up to date with auxilium-services--common."
            )

    def go(self) -> None:
        self._check_schema()

        administrators = self.read_from_database(
            DatabaseTarget.AUXILIUM_3,
            "SELECT id, email_address, full_name FROM user__users "
            "WHERE is_administrator = 1 AND merged_into_user_id IS NULL ORDER BY created_at_utc, id",
        )
        if not administrators:
            raise PreflightError(
                f"The target database {self.configuration.target.database} has no administrator, so it hasn't been "
                f"initialised. Run the admin tools' initialise-instance command against it first."
            )

        users = self.read_from_database(
            DatabaseTarget.AUXILIUM_3,
            "SELECT id, email_address FROM user__users WHERE email_address IS NOT NULL",
        )
        enumerators = self.read_from_database(
            DatabaseTarget.AUXILIUM_3,
            "SELECT id, canonical_name, scope FROM enumerator__enumerators",
        )
        enumerator_values = self.read_from_database(
            DatabaseTarget.AUXILIUM_3,
            "SELECT id, enum_type_id, canonical_name FROM enumerator__enumerator_values",
        )
        enumerator_translations = self.read_from_database(
            DatabaseTarget.AUXILIUM_3,
            "SELECT data_enumerator_id, language_code FROM enumerator__enumerator_translations",
        )
        value_translations = self.read_from_database(
            DatabaseTarget.AUXILIUM_3,
            "SELECT data_enumerator_value_id, language_code FROM enumerator__enumerator_value_translations",
        )
        counts = {
            table: self.read_from_database(DatabaseTarget.AUXILIUM_3, f"SELECT COUNT(*) AS n FROM `{table}`")[0]["n"]
            for table in ("user__users", "case__cases")
        }

        values_by_enumerator: dict[str, dict[str, str]] = {}
        for row in enumerator_values:
            values_by_enumerator.setdefault(row["enum_type_id"], {})[row["canonical_name"]] = row["id"]

        state = {
            "database": self.configuration.target.database,
            "migrationActorUserId": administrators[0]["id"],
            "administrators": administrators,
            # MariaDB compares these case-insensitively (utf8mb4 *_ci collation), so normalise the same way
            "userIdsByEmailAddress": {
                row["email_address"].strip().casefold(): row["id"] for row in users if row["email_address"].strip()
            },
            "enumeratorIdsByCanonicalName": {row["canonical_name"]: row["id"] for row in enumerators},
            "enumeratorValueIdsByEnumerator": values_by_enumerator,
            "enumeratorTranslationKeys": sorted(
                f"{row['data_enumerator_id']}|{row['language_code']}" for row in enumerator_translations
            ),
            "enumeratorValueTranslationKeys": sorted(
                f"{row['data_enumerator_value_id']}|{row['language_code']}" for row in value_translations
            ),
            "existingRowCounts": counts,
            # columns the plan must never leave NULL (checked before anything is written)
            "notNullColumns": {
                table: sorted(c for c in self.not_null_columns.get(table, []) if c in columns)
                for table, columns in TARGET_TABLES.items()
            },
        }
        self.write_to_cache_file(target=DumpFile.AUX_1_TO_3_STEP_4_TARGET_STATE, data=state)

        print(
            f"    target {self.configuration.target.describe()} OK: schema matches, "
            f"{counts['user__users']} existing user(s), {counts['case__cases']} existing case(s); "
            f"migrated rows will be attributed to administrator {administrators[0]['email_address']} where Auxilium 1 "
            f"didn't record who did something"
        )
