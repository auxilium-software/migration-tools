from common.enums.dump_file import DumpFile
from common.superclasses.migration_step import MigrationStep


class Step1BDataImport(MigrationStep):
    """
    Uses a previously saved step 1 dump (cache/<name>.json) instead of reading the Auxilium 1 database.
    """

    def go(self, target: str) -> bool:
        data = self.read_cache_file(target)
        self.write_to_cache_file(target=DumpFile.AUX_1_TO_3_STEP_1_DB_DUMP, data=data)
        return True
