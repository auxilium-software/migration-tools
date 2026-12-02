from common.auxilium1.enums.relation_type import RelationType
from runners.auxilium_1_to_3.mapping import Mapping, UnownedDataPointerAction
from common.enums.dump_file import DumpFile
from common.superclasses.migration_step import MigrationStep


POINTER_FIELDS = (
    "dataType",
    "objectSchema",
    "mimeType",
    "flags",
    "objectSize",
    "dataLocation",
    "dataAccess",
    "dataAccessEncoding",
    "decryptionFailed",
    "documentDate",
    "creationTimestamp",
)


class Step2Index(MigrationStep):
    # in order of preference: whose record an unowned pointer is attached to
    ADOPTING_RELATIONS = (RelationType.SENDER.value, RelationType.RECIPIENT.value)

    def __init__(self, configuration):
        super().__init__(configuration)
        self.mapping = Mapping(configuration.mapping_file)
        self.unprocessed_data = {}
        self.builder = {}

    @staticmethod
    def _pointer_entry(data_pointer_details: dict) -> dict:
        entry = {field: data_pointer_details.get(field) for field in POINTER_FIELDS}
        entry["relations"] = []
        entry["parentDataUuid"] = None
        entry["adoptedVia"] = None
        return entry

    def _root_owner(self, data_uuid: str) -> tuple[str | None, str | None]:
        all_pointers = self.unprocessed_data["dataPointers"]
        parent = None
        current = data_uuid
        for _ in range(32):  # guards against ownership cycles
            owner_uuid = all_pointers[current]["ownerUuid"]
            if owner_uuid in self.builder["users"] or owner_uuid in self.builder["cases"]:
                return owner_uuid, parent
            if owner_uuid not in all_pointers:
                return None, parent
            if parent is None:
                parent = owner_uuid
            current = owner_uuid
        return None, parent

    def _describe(self, some_uuid: str | None) -> str:
        if some_uuid is None:
            return "null"
        if some_uuid in self.builder["users"]:
            return "user"
        if some_uuid in self.builder["cases"]:
            return "case"
        if some_uuid in self.pointer_index:
            return "dataPointer"
        pointer = self.unprocessed_data["dataPointers"].get(some_uuid)
        if pointer is not None:
            return "historicalDataPointer" if pointer["historical"] == 1 else "orphanedDataPointer"
        return "unknown"

    def process_data_pointers(self) -> None:
        for data_uuid, data_pointer_details in self.unprocessed_data["dataPointers"].items():
            if data_pointer_details["historical"] == 1:
                self.builder["unmigrated"]["historicalDataPointers"] += 1
                continue

            owner_uuid, parent_uuid = self._root_owner(data_uuid)
            if owner_uuid is None:
                self.builder["unmigrated"]["orphanedDataPointers"].append({
                    "dataUuid": data_uuid,
                    "ownerUuid": data_pointer_details["ownerUuid"],
                    "dataType": data_pointer_details["dataType"],
                    "objectSchema": data_pointer_details["objectSchema"],
                })
                continue

            owner = self.builder["users"].get(owner_uuid) or self.builder["cases"][owner_uuid]
            entry = self._pointer_entry(data_pointer_details)
            entry["parentDataUuid"] = parent_uuid
            owner["dataPointers"][data_uuid] = entry
            self.pointer_index[data_uuid] = entry

    def adopt_unowned_data_pointers(self) -> None:
        if self.mapping.unowned_data_pointers != UnownedDataPointerAction.ATTACH_TO_RELATED_USER:
            return

        orphans = {p["dataUuid"]: p for p in self.builder["unmigrated"]["orphanedDataPointers"]}
        related: dict[str, dict[str, list[str]]] = {}
        for relation in self.unprocessed_data["relations"]:
            for pointer_uuid, other_uuid in ((relation["isUuid"], relation["pointsTo"]), (relation["pointsTo"], relation["isUuid"])):
                if pointer_uuid in orphans and other_uuid in self.builder["users"]:
                    users = related.setdefault(pointer_uuid, {}).setdefault(relation["relationType"], [])
                    if other_uuid not in users:
                        users.append(other_uuid)

        adopted = []
        for pointer_uuid, by_type in related.items():
            for relation_type in self.ADOPTING_RELATIONS:
                users = by_type.get(relation_type) or []
                if len(users) == 1:
                    entry = self._pointer_entry(self.unprocessed_data["dataPointers"][pointer_uuid])
                    entry["adoptedVia"] = relation_type
                    self.builder["users"][users[0]]["dataPointers"][pointer_uuid] = entry
                    self.pointer_index[pointer_uuid] = entry
                    adopted.append(pointer_uuid)
                    break

        adopted_set = set(adopted)
        self.builder["unmigrated"]["orphanedDataPointers"] = [
            p for p in self.builder["unmigrated"]["orphanedDataPointers"] if p["dataUuid"] not in adopted_set
        ]
        if adopted:
            print(f"    attached {len(adopted)} unowned data pointer(s) to their sender/recipient")

    def process_relations(self) -> None:
        users = self.builder["users"]
        cases = self.builder["cases"]

        for relation_details in self.unprocessed_data["relations"]:
            is_uuid = relation_details["isUuid"]
            relation_type = relation_details["relationType"]
            points_to = relation_details["pointsTo"]

            # user -> case: access to the case (mapped to clients/workers in the plan via mapping.json)
            if is_uuid in users and points_to in cases:
                cases[points_to]["userRelations"].append({"userUuid": is_uuid, "relationType": relation_type})

            # case -> user (older Auxilium 1 records stored some of these the other way round)
            elif is_uuid in cases and points_to in users:
                cases[is_uuid]["userRelations"].append({"userUuid": points_to, "relationType": relation_type})

            # anything involving a data pointer (sender/recipient of a message, subject of a document, ...)
            elif is_uuid in self.pointer_index or points_to in self.pointer_index:
                pointer_uuid, other_uuid, direction = (
                    (is_uuid, points_to, "outgoing") if is_uuid in self.pointer_index
                    else (points_to, is_uuid, "incoming")
                )
                self.pointer_index[pointer_uuid]["relations"].append({
                    "relationType": relation_type,
                    "otherUuid": other_uuid,
                    "otherKind": "user" if other_uuid in users else "case" if other_uuid in cases
                    else "dataPointer" if other_uuid in self.pointer_index else "unknown",
                    "direction": direction,
                })

            else:
                self.builder["unmigrated"]["unresolvedRelations"].append({
                    **relation_details,
                    "isKind": self._describe(is_uuid),
                    "pointsToKind": self._describe(points_to),
                })

        known_types = {t.value for t in RelationType}
        unknown_types = sorted({
            r["relationType"] for case in cases.values() for r in case["userRelations"]
            if r["relationType"] not in known_types
        })
        if unknown_types:
            print(f"    note: relation types not in the RelationType enum: {unknown_types}")

    def process_enumerators(self) -> None:
        self.builder["enumeratorDefinitions"] = self.unprocessed_data["enumeratorDefinitions"]

    def go(self) -> None:
        self.unprocessed_data = self.read_cache_file(target=DumpFile.AUX_1_TO_3_STEP_1_DB_DUMP)
        self.pointer_index = {}

        self.builder = {
            "users": self.unprocessed_data["users"],
            "cases": self.unprocessed_data["cases"],
            "enumeratorDefinitions": {},
            "unmigrated": {
                "historicalDataPointers": 0,
                "orphanedDataPointers": [],
                "unresolvedRelations": [],
            },
        }

        for user_details in self.builder["users"].values():
            user_details["dataPointers"] = {}

        for case_details in self.builder["cases"].values():
            case_details["dataPointers"] = {}
            case_details["userRelations"] = []

        self.process_data_pointers()
        self.adopt_unowned_data_pointers()
        self.process_relations()
        self.process_enumerators()

        self.write_to_cache_file(target=DumpFile.AUX_1_TO_3_STEP_2_INDEX, data=self.builder)

        unmigrated = self.builder["unmigrated"]
        nested = sum(1 for entry in self.pointer_index.values() if entry["parentDataUuid"])
        print(
            f"    indexed {len(self.pointer_index)} current data pointers ({nested} via a parent pointer, "
            f"{unmigrated['historicalDataPointers']} historical versions skipped, "
            f"{len(unmigrated['orphanedDataPointers'])} orphaned, "
            f"{len(unmigrated['unresolvedRelations'])} unresolved relations)"
        )
        self._print_breakdown(
            "orphaned data pointers by owner / schema",
            (f"owner {self._describe(p['ownerUuid'])}, {p['objectSchema']}" for p in unmigrated["orphanedDataPointers"]),
        )
        self._print_breakdown(
            "unresolved relations",
            (f"{r['isKind']} -{r['relationType']}-> {r['pointsToKind']}" for r in unmigrated["unresolvedRelations"]),
        )

    @staticmethod
    def _print_breakdown(title: str, keys) -> None:
        tally = {}
        for key in keys:
            tally[key] = tally.get(key, 0) + 1
        if tally:
            print(f"    {title}:")
            for key, count in sorted(tally.items(), key=lambda kv: -kv[1]):
                print(f"        {count:>6}  {key}")
