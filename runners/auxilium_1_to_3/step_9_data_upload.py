import base64
import hashlib

from common.auxilium1.enums.data_location import DataLocation
from common.auxilium3.target_schema import TARGET_TABLES, insert_statement
from common.enums.database_target import DatabaseTarget
from common.enums.dump_file import DumpFile
from common.superclasses.migration_step import MigrationStep


class UploadError(Exception):
    pass


class Step9DataUpload(MigrationStep):
    ID_CHUNK_SIZE = 1000

    def _existing_ids(self, cursor, table: str, ids: list[str]) -> set[str]:
        found = set()
        for i in range(0, len(ids), self.ID_CHUNK_SIZE):
            chunk = ids[i:i + self.ID_CHUNK_SIZE]
            cursor.execute(f"SELECT id FROM `{table}` WHERE id IN ({', '.join(['%s'] * len(chunk))})", chunk)
            found.update(row["id"] for row in cursor.fetchall())
        return found

    def _delete_ids(self, cursor, table: str, ids: list[str]) -> int:
        deleted = 0
        for i in range(0, len(ids), self.ID_CHUNK_SIZE):
            chunk = ids[i:i + self.ID_CHUNK_SIZE]
            deleted += cursor.execute(f"DELETE FROM `{table}` WHERE id IN ({', '.join(['%s'] * len(chunk))})", chunk)
        return deleted

    def _file_bytes(self, lfs_file: dict) -> bytes:
        source = lfs_file["source"]
        if source["dataLocation"] == DataLocation.IN_DATABASE.value:
            if source.get("dataAccessEncoding") == "base64":
                return base64.b64decode(source["dataAccess"])
            return (source["dataAccess"] or "").encode("utf-8")
        with open(self.decrypted_file_path(source["dataAccess"]), "rb") as f:
            return f.read()

    def _write_lfs_files(self, lfs_files: list[dict]) -> None:
        if not lfs_files:
            return
        output_directory = self.configuration.aux3_lfs_output_directory
        if output_directory is None:
            raise UploadError(
                f"There are {len(lfs_files)} files to migrate but AUX_3_LFS_OUTPUT_DIRECTORY isn't set. Point it at the Auxilium|3 LFS directory (or a staging copy of it to rsync across)."
            )
        output_directory.mkdir(parents=True, exist_ok=True)
        for lfs_file in lfs_files:
            content = self._file_bytes(lfs_file)
            if hashlib.sha256(content).hexdigest() != lfs_file["sha256"]:
                raise UploadError(f"{lfs_file['fileName']}: source content changed since the plan was built - re-run from the plan stage")
            (output_directory / lfs_file["fileName"]).write_bytes(content)
        print(f"    wrote {len(lfs_files)} file(s) to {output_directory}")

    def go(self) -> None:
        plan = self.read_cache_file(target=DumpFile.AUX_1_TO_3_STEP_5_PLAN)
        tables: dict[str, list[dict]] = plan["tables"]

        if plan["report"]["target"] != self.configuration.target.describe():
            raise UploadError(
                f"The plan was built for {plan['report']['target']}, not {self.configuration.target.describe()} - re-run from the preflight stage."
            )

        if self.configuration.dry_run:
            print("    dry run - nothing written. Would insert:")
            for table, rows in tables.items():
                if rows:
                    print(f"        {table}: {len(rows)}")
            print(f"        LFS files: {len(plan['lfsFiles'])}")
            return

        with self.connect(DatabaseTarget.AUXILIUM_3) as conn:
            try:
                with conn.cursor() as cursor:
                    already_there = {
                        table: self._existing_ids(cursor, table, [row["id"] for row in rows])
                        for table, rows in tables.items() if rows
                    }
                    already_there = {table: ids for table, ids in already_there.items() if ids}

                    if already_there and not self.configuration.replace:
                        summary = ", ".join(f"{table} ({len(ids)})" for table, ids in already_there.items())
                        raise UploadError(
                            f"The target already contains rows from an earlier migration run: {summary}. Re-run with --replace to delete and re-import them."
                        )

                    if self.configuration.replace:
                        for table in reversed(list(TARGET_TABLES)):
                            ids = [row["id"] for row in tables.get(table, [])]
                            if ids:
                                deleted = self._delete_ids(cursor, table, ids)
                                if deleted:
                                    print(f"    removed {deleted} previously migrated row(s) from {table}")

                    self._write_lfs_files(plan["lfsFiles"])

                    for table in TARGET_TABLES:
                        rows = tables.get(table, [])
                        if rows:
                            self.write_many(cursor, insert_statement(table), rows)
                            print(f"    inserted {len(rows)} into {table}")

                conn.commit()
            except Exception:
                conn.rollback()
                print("    rolled back - the target database is unchanged")
                raise

        print("    committed")
