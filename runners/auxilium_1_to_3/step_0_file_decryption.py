from common.auxilium1.common.decryption_manager import DecryptionManager
from common.auxilium1.common.file_header import FileHeader, metadata_path
from common.auxilium1.enums.encryption_format import EncryptionFormat
from common.configuration import Configuration
from common.superclasses.migration_step import MigrationStep


ENCRYPTED_INDICATORS = (ord(EncryptionFormat.JSON.value), ord(EncryptionFormat.PACK.value))


class Step0FileDecryption(MigrationStep):
    def __init__(self, configuration: Configuration):
        super().__init__(configuration)

    def _decrypt(self, decryption_manager: DecryptionManager, raw: bytes) -> tuple[bytes, FileHeader | None, str]:
        # 1. plain encrypted file
        if raw[:1] and raw[0] in ENCRYPTED_INDICATORS:
            try:
                return decryption_manager.decrypt_bytes(raw), None, "encrypted"
            except Exception:
                pass  # might be a header whose MIME length happens to be '{' or 'p'

        # 2. plaintext MIME/filename header, then the content
        header = FileHeader.parse(raw)
        if header is None:
            raise ValueError(f"not encrypted and no MIME/filename header (first 16 bytes: {raw[:16].hex(' ')})")

        payload = header.payload
        if payload[:1] and payload[0] in ENCRYPTED_INDICATORS:
            try:
                return decryption_manager.decrypt_bytes(payload), header, "header + encrypted"
            except Exception:
                pass

        looks_right = header.payload_looks_like_its_type()
        if looks_right is False:
            raise ValueError(
                f"header says {header.mime_type!r} ({header.file_name!r}) but the content after it is neither decryptable nor a plain {header.mime_type} (first 16 bytes: {payload[:16].hex(' ')})"
            )
        return payload, header, "header + plain" if looks_right else "header + plain (type unchecked)"

    def go(self) -> None:
        source_directory = self.configuration.aux1_encrypted_files_directory
        output_directory = self.configuration.aux1_decrypted_files_directory

        if source_directory is None:
            print("    AUX_1_ENCRYPTED_FILES_DIRECTORY not set - skipping (fine if Auxilium 1 kept everything in the database)")
            return
        if output_directory is None:
            raise RuntimeError("AUX_1_DECRYPTED_FILES_DIRECTORY must be set when AUX_1_ENCRYPTED_FILES_DIRECTORY is.")
        if not source_directory.is_dir():
            raise FileNotFoundError(f"AUX_1_ENCRYPTED_FILES_DIRECTORY {source_directory} is not a directory")

        output_directory.mkdir(parents=True, exist_ok=True)
        decryption_manager = DecryptionManager(
            encryption_key=self.configuration.aux1_encryption_key,
            encryption_algorithm=self.configuration.aux1_encryption_algorithm,
        )

        tally = {}
        failures = []
        for encrypted_path in sorted(source_directory.glob("*.bin")):
            output_path = output_directory / encrypted_path.name
            try:
                content, header, how = self._decrypt(decryption_manager, encrypted_path.read_bytes())
            except ValueError as e:
                failures.append(f"{encrypted_path.name}: {e}")
                continue

            output_path.write_bytes(content)
            if header is not None:
                header.write_metadata(output_path)  # original filename + MIME type, used for the Auxilium|3 file
            else:
                metadata_path(output_path).unlink(missing_ok=True)
            tally[how] = tally.get(how, 0) + 1

        print(f"    {sum(tally.values())} file(s) into {output_directory}: "
              + ", ".join(f"{n} {how}" for how, n in sorted(tally.items())))
        if failures:
            # not fatal here: the plan reports any data pointer whose file is missing
            print(f"    WARNING: {len(failures)} file(s) could not be decoded:")
            for failure in failures:
                print(f"        {failure}")
