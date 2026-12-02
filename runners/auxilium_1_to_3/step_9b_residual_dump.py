from common.enums.dump_file import DumpFile
from common.superclasses.migration_step import MigrationStep


class Step9bResidualDump(MigrationStep):

    def go(self) -> None:
        plan = self.read_cache_file(target=DumpFile.AUX_1_TO_3_STEP_5_PLAN)
        report = plan["report"]
        report["dryRun"] = self.configuration.dry_run
        path = self.write_to_cache_file(target=DumpFile.AUX_1_TO_3_STEP_9_REPORT, data=report)

        print(f"    report written to {path}")
        print("    rows:")
        for table, count in report["rowCounts"].items():
            if count:
                print(f"        {table}: {count}")
        if report["lfsFileCount"]:
            print(f"        files: {report['lfsFileCount']} ({report['lfsBytes'] / 1_048_576:.1f} MiB)")
        if report["usersMatchedToExistingAccounts"]:
            print(f"    {len(report['usersMatchedToExistingAccounts'])} Auxilium 1 user(s) attached to existing Auxilium|3 accounts by email address")
        flagged = report.get("flaggedCaseRelations") or []
        if flagged:
            by_label = {}
            for entry in flagged:
                by_label.setdefault(entry["label"], []).append(entry)
            for label, entries in by_label.items():
                people = {e["userUuid"] for e in entries}
                print(f"    {label}s: {len(people)} {'person' if len(people) == 1 else 'people'} on {len(entries)} case(s), recorded on each case as '{label}' "
                      f"(given {entries[0]['caseAccessGranted'] or 'no'} access):")
                for entry in entries:
                    who = f"{entry['fullName']} <{entry['emailAddress']}>" if entry["emailAddress"] else entry["fullName"]
                    print(f"        {who}  [{entry['accountType']}]  ->  {entry['caseTitle'] or entry['caseUuid']}")
        if report["warningCounts"]:
            print("    warnings:")
            for category, count in report["warningCounts"].items():
                print(f"        {category}: {count}")
        not_migrated = {k: v for k, v in report["unmigratedCounts"].items() if v}
        if not_migrated:
            print("    not migrated (details in the report):")
            for category, count in not_migrated.items():
                print(f"        {category}: {count}")
