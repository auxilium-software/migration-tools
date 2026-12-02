import os
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

from common.enums.database_target import DatabaseTarget


PROJECT_ROOT = Path(__file__).resolve().parent.parent
CACHE_DIRECTORY = PROJECT_ROOT / "cache"


@dataclass(frozen=True)
class DatabaseConnectionSettings:
    hostname: str
    port: int
    username: str
    password: str
    database: str

    def describe(self) -> str:
        return f"{self.username}@{self.hostname}:{self.port}/{self.database}"


@dataclass
class Configuration:
    source: DatabaseConnectionSettings
    target: DatabaseConnectionSettings

    aux1_encryption_key: str | None
    aux1_encryption_algorithm: str | None
    aux1_encrypted_files_directory: Path | None
    aux1_decrypted_files_directory: Path | None
    aux1_source_timezone: ZoneInfo

    aux3_lfs_output_directory: Path | None
    aux3_lfs_path_prefix: str | None

    mapping_file: Path
    dry_run: bool = False
    replace: bool = False

    extra: dict = field(default_factory=dict)

    def connection_for(self, target: DatabaseTarget) -> DatabaseConnectionSettings:
        return self.source if target == DatabaseTarget.AUXILIUM_1 else self.target

    @staticmethod
    def load(
        source_database: str | None = None,
        target_database: str | None = None,
        mapping_file: str | None = None,
        dry_run: bool = False,
        replace: bool = False,
    ) -> "Configuration":
        load_dotenv(PROJECT_ROOT / ".env")

        source = Configuration._connection(DatabaseTarget.AUXILIUM_1, source_database)
        target = Configuration._connection(DatabaseTarget.AUXILIUM_3, target_database)

        if (source.hostname, source.port, source.database) == (target.hostname, target.port, target.database):
            raise ConfigurationError(
                f"The source and target are the same database ({source.describe()}). "
                f"Point the target at a separate, freshly initialised Auxilium|3 database."
            )

        return Configuration(
            source=source,
            target=target,
            aux1_encryption_key=os.getenv("AUX_1_ENCRYPTION_KEY"),
            aux1_encryption_algorithm=os.getenv("AUX_1_ENCRYPTION_ALGORITHM"),
            aux1_encrypted_files_directory=Configuration._optional_path("AUX_1_ENCRYPTED_FILES_DIRECTORY"),
            aux1_decrypted_files_directory=Configuration._optional_path("AUX_1_DECRYPTED_FILES_DIRECTORY"),
            aux1_source_timezone=ZoneInfo(os.getenv("AUX_1_SOURCE_TIMEZONE") or "UTC"),
            aux3_lfs_output_directory=Configuration._optional_path("AUX_3_LFS_OUTPUT_DIRECTORY"),
            aux3_lfs_path_prefix=(os.getenv("AUX_3_LFS_PATH_PREFIX") or "").rstrip("/") or None,
            mapping_file=Path(mapping_file) if mapping_file else PROJECT_ROOT / "runners" / "auxilium_1_to_3" / "mapping.json",
            dry_run=dry_run,
            replace=replace,
        )

    @staticmethod
    def _connection(target: DatabaseTarget, database_override: str | None) -> DatabaseConnectionSettings:
        def setting(name: str, default: str | None = None) -> str | None:
            return os.getenv(f"{target.value}_MARIADB_{name}") or os.getenv(f"MARIADB_{name}") or default

        database = database_override or os.getenv(f"{target.value}_MARIADB_DATABASE")
        if not database:
            raise ConfigurationError(
                f"No database name for {target.name}: pass it on the command line or set {target.value}_MARIADB_DATABASE."
            )

        hostname = setting("HOSTNAME")
        username = setting("USERNAME")
        if not hostname or not username:
            raise ConfigurationError(
                f"No MariaDB connection details for {target.name}: set MARIADB_HOSTNAME / MARIADB_USERNAME / "
                f"MARIADB_PASSWORD (or the {target.value}_MARIADB_* equivalents)."
            )

        return DatabaseConnectionSettings(
            hostname=hostname,
            port=int(setting("PORT", "3306")),
            username=username,
            password=setting("PASSWORD", "") or "",
            database=database,
        )

    @staticmethod
    def _optional_path(variable: str) -> Path | None:
        value = os.getenv(variable)
        return Path(value) if value else None


class ConfigurationError(Exception):
    pass
