import hashlib
import uuid

from common.auxilium3.enums.database_object_type import DatabaseObjectType


class UUIDUtilities:
    _MIGRATION_NAME_PREFIX = "Auxilium1Migration"

    @staticmethod
    def namespace_for(object_type: DatabaseObjectType) -> uuid.UUID:
        raw = bytearray(hashlib.sha1(object_type.value.encode("utf-8")).digest()[:16])
        raw[6] = (raw[6] & 0x0F) | 0x50
        raw[8] = (raw[8] & 0x3F) | 0x80
        return uuid.UUID(bytes_le=bytes(raw))

    @staticmethod
    def generate_v5(namespace: uuid.UUID, name: str) -> uuid.UUID:
        digest = bytearray(hashlib.sha1(namespace.bytes + name.encode("utf-8")).digest()[:16])
        digest[6] = (digest[6] & 0x0F) | 0x50
        digest[8] = (digest[8] & 0x3F) | 0x80
        return uuid.UUID(bytes=bytes(digest))

    @staticmethod
    def for_migrated(object_type: DatabaseObjectType, *source_keys: str) -> str:
        name = f"{object_type.name}_{UUIDUtilities._MIGRATION_NAME_PREFIX}_" + "_".join(source_keys)
        return str(UUIDUtilities.generate_v5(UUIDUtilities.namespace_for(object_type), name))
