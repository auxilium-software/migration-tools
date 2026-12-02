import hashlib

from common.auxilium3.target_schema import TARGET_TABLES
from common.enums.database_target import DatabaseTarget
from common.enums.dump_file import DumpFile
from common.superclasses.migration_step import MigrationStep


class VerificationError(Exception):
    pass


class Step10Verify(MigrationStep):
    ID_CHUNK_SIZE = 1000

    def go(self) -> None:
        if self.configuration.dry_run:
            print("    dry run - nothing to verify")
            return

        plan = self.read_cache_file(target=DumpFile.AUX_1_TO_3_STEP_5_PLAN)
        problems = []

        with self.connect(DatabaseTarget.AUXILIUM_3) as conn:
            with conn.cursor() as cursor:
                for table in TARGET_TABLES:
                    ids = [row["id"] for row in plan["tables"].get(table, [])]
                    found = 0
                    for i in range(0, len(ids), self.ID_CHUNK_SIZE):
                        chunk = ids[i:i + self.ID_CHUNK_SIZE]
                        cursor.execute(
                            f"SELECT COUNT(*) AS n FROM `{table}` WHERE id IN ({', '.join(['%s'] * len(chunk))})", chunk
                        )
                        found += cursor.fetchone()["n"]
                    if found != len(ids):
                        problems.append(f"{table}: planned {len(ids)}, found {found}")

        output_directory = self.configuration.aux3_lfs_output_directory
        for lfs_file in plan["lfsFiles"]:
            path = output_directory / lfs_file["fileName"] if output_directory else None
            if path is None or not path.exists():
                problems.append(f"LFS file {lfs_file['fileName']} is missing")
            elif hashlib.sha256(path.read_bytes()).hexdigest() != lfs_file["sha256"]:
                problems.append(f"LFS file {lfs_file['fileName']} doesn't match its planned hash")

        if problems:
            raise VerificationError("Verification failed:\n    " + "\n    ".join(problems))

        total = sum(len(rows) for rows in plan["tables"].values())
        print(f"    verified {total} rows and {len(plan['lfsFiles'])} file(s) in {self.configuration.target.describe()}")
