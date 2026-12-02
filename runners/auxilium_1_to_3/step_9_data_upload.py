import base64
import hashlib
import shutil
from pathlib import Path

from common.auxilium1.enums.data_location import DataLocation
from common.auxilium3.target_schema import TARGET_TABLES, insert_statement
from common.enums.database_target import DatabaseTarget
from common.enums.dump_file import DumpFile
from common.superclasses.migration_step import MigrationStep


class UploadError(Exception):
    pass


class Step9DataUpload(MigrationStep):
    ID_CHUNK_SIZE = 1000
    HASH_CHUNK_SIZE = 1024 * 1024

    def __init__(self, configuration):
        super().__init__(configuration)
        self._moved_files: list[tuple[Path, Path]] = []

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

    @classmethod
    def _sha256_of_file(cls, path: Path) -> str:
        digest = hashlib.sha256()
        with open(path, "rb") as f:
            while chunk := f.read(cls.HASH_CHUNK_SIZE):
                digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def _in_database_bytes(source: dict) -> bytes:
        if source.get("dataAccessEncoding") == "base64":
            return base64.b64decode(source["dataAccess"])
        return (source["dataAccess"] or "").encode("utf-8")

    def _write_in_database_file(self, lfs_file: dict, destination: Path) -> None:
        content = self._in_database_bytes(lfs_file["source"])
        if hashlib.sha256(content).hexdigest() != lfs_file["sha256"]:
            raise UploadError(f"{lfs_file['fileName']}: source content changed since the plan was built - re-run from the plan stage")
        destination.write_bytes(content)

    def _move_local_file(self, lfs_file: dict, destination: Path, already_moved: dict[Path, Path]) -> str:
        source_path = self.decrypted_file_path(lfs_file["source"]["dataAccess"])

        if source_path in already_moved:
            moved_to = already_moved[source_path]
            if moved_to != destination:
                if self._sha256_of_file(moved_to) != lfs_file["sha256"]:
                    raise UploadError(f"{lfs_file['fileName']}: source content changed since the plan was built - re-run from the plan stage")
                shutil.copyfile(moved_to, destination)
            return "copied"

        if not source_path.exists():
            if destination.exists() and self._sha256_of_file(destination) == lfs_file["sha256"]:
                return "already in place"
            raise UploadError(
                f"{lfs_file['fileName']}: decrypted file {source_path} is missing and no matching copy is in the LFS directory "
                f"- re-run from the decrypt stage"
            )

        if self._sha256_of_file(source_path) != lfs_file["sha256"]:
            raise UploadError(f"{lfs_file['fileName']}: source content changed since the plan was built - re-run from the plan stage")

        shutil.move(str(source_path), str(destination))
        self._moved_files.append((source_path, destination))
        already_moved[source_path] = destination
        return "moved"

    def _write_lfs_files(self, lfs_files: list[dict]) -> None:
        if not lfs_files:
            return
        output_directory = self.configuration.aux3_lfs_output_directory
        if output_directory is None:
            raise UploadError(
                f"There are {len(lfs_files)} files to migrate but AUX_3_LFS_OUTPUT_DIRECTORY isn't set. Point it at the Auxilium|3 LFS directory (or a staging copy of it to rsync across)."
            )
        output_directory.mkdir(parents=True, exist_ok=True)

        tally: dict[str, int] = {}
        already_moved: dict[Path, Path] = {}
        for lfs_file in lfs_files:
            destination = output_directory / lfs_file["fileName"]
            if lfs_file["source"]["dataLocation"] == DataLocation.IN_DATABASE.value:
                self._write_in_database_file(lfs_file, destination)
                how = "written from the database"
            else:
                how = self._move_local_file(lfs_file, destination, already_moved)
            tally[how] = tally.get(how, 0) + 1

        print(f"    {len(lfs_files)} file(s) into {output_directory}: "
              + ", ".join(f"{n} {how}" for how, n in sorted(tally.items())))

    def _restore_moved_files(self) -> None:
        if not self._moved_files:
            return
        restored = 0
        failures = []
        for source_path, destination in reversed(self._moved_files):
            try:
                shutil.move(str(destination), str(source_path))
                restored += 1
            except OSError as e:
                failures.append(f"{destination} -> {source_path}: {e}")
        self._moved_files.clear()
        print(f"    moved {restored} file(s) back into {self.configuration.aux1_decrypted_files_directory}")
        if failures:
            print(f"    WARNING: {len(failures)} file(s) could not be moved back - re-run from the decrypt stage to recreate them:")
            for failure in failures:
                print(f"        {failure}")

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
                self._restore_moved_files()
                raise

        self._moved_files.clear()
        print("    committed")
