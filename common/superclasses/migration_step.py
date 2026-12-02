import base64
import json
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import pymysql

from common.auxilium1.enums.data_location import DataLocation
from common.configuration import CACHE_DIRECTORY, Configuration
from common.enums.database_target import DatabaseTarget
from common.enums.dump_file import DumpFile


class MigrationStep:

    def __init__(self, configuration: Configuration):
        self.configuration = configuration

    ####################################################################################################
    # DATABASE
    @contextmanager
    def connect(self, target: DatabaseTarget, autocommit: bool = False):
        settings = self.configuration.connection_for(target)
        conn = pymysql.connect(
            host=settings.hostname,
            port=settings.port,
            user=settings.username,
            password=settings.password,
            db=settings.database,
            charset="utf8mb4",
            cursorclass=pymysql.cursors.DictCursor,
            autocommit=autocommit,
        )
        try:
            with conn.cursor() as cursor:
                # everything in Auxilium|3 is stored as UTC; make sure UTC_TIMESTAMP() style defaults agree
                cursor.execute("SET time_zone = '+00:00'")
            yield conn
        finally:
            conn.close()

    def read_from_database(self, target: DatabaseTarget, query: str, args: tuple | dict | None = None) -> list[dict]:
        with self.connect(target) as conn:
            with conn.cursor() as cursor:
                cursor.execute(query, args)
                return list(cursor.fetchall())

    @staticmethod
    def write_many(cursor, query: str, args_list: list, chunk_size: int = 500) -> None:
        if not args_list:
            return
        query = query.strip().rstrip(";")
        for i in range(0, len(args_list), chunk_size):
            cursor.executemany(query, args_list[i:i + chunk_size])

    ####################################################################################################
    # CACHE
    @staticmethod
    def cache_path(target: DumpFile | str) -> Path:
        name = target.value if isinstance(target, DumpFile) else target
        return CACHE_DIRECTORY / f"{name}.json"

    def read_cache_file(self, target: DumpFile | str):
        path = self.cache_path(target)
        if not path.exists():
            raise FileNotFoundError(
                f"Cache file {path} does not exist - run the earlier migration stages first."
            )
        with open(path, encoding="utf-8") as json_file:
            return json.load(json_file)

    def write_to_cache_file(self, target: DumpFile | str, data) -> Path:
        path = self.cache_path(target)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as json_file:
            json.dump(data, json_file, indent=4, sort_keys=False, ensure_ascii=False, default=str)
        return path

    ####################################################################################################
    # AUXILIUM 1 DATA ACCESS
    def decrypted_file_path(self, data_access: str) -> Path:
        directory = self.configuration.aux1_decrypted_files_directory
        if directory is None:
            raise RuntimeError(
                "AUX_1_DECRYPTED_FILES_DIRECTORY is not set, but the Auxilium 1 data references files stored on disk."
            )
        return directory / data_access.split("/")[-1]  # just the filename

    def grab_data_from_data_location_automatically(self, data_location: str, data_access: str) -> str:
        if data_location == DataLocation.IN_DATABASE.value:
            return data_access

        with open(self.decrypted_file_path(data_access), "rb") as f:
            return f.read().decode("utf-8")

    def grab_bytes_from_data_location_automatically(self, pointer_details: dict) -> bytes:
        if pointer_details["dataLocation"] == DataLocation.IN_DATABASE.value:
            if pointer_details.get("dataAccessEncoding") == "base64":
                return base64.b64decode(pointer_details["dataAccess"])
            return (pointer_details["dataAccess"] or "").encode("utf-8")

        with open(self.decrypted_file_path(pointer_details["dataAccess"]), "rb") as f:
            return f.read()

    ####################################################################################################
    # DATES
    def to_utc_mysql_datetime(self, value: str | None) -> str | None:
        if value is None or value == "":
            return None
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=self.configuration.aux1_source_timezone)
        return parsed.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    @staticmethod
    def utc_now_mysql_datetime() -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
