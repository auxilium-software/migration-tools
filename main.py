import argparse
import sys

import pymysql
from enum import Enum

from common.configuration import Configuration, ConfigurationError
from runners.auxilium_1_to_3.mapping import MappingError
from runners.auxilium_1_to_3.step_0_file_decryption import Step0FileDecryption
from runners.auxilium_1_to_3.step_1_db_dump import Step1DbDump
from runners.auxilium_1_to_3.step_1b_data_import import Step1BDataImport
from runners.auxilium_1_to_3.step_2_index import Step2Index
from runners.auxilium_1_to_3.step_3_promote_properties import Step3PromoteProperties
from runners.auxilium_1_to_3.step_4_target_preflight import PreflightError, Step4TargetPreflight
from runners.auxilium_1_to_3.step_5_build_plan import PlanError, Step5BuildPlan
from runners.auxilium_1_to_3.step_9_data_upload import Step9DataUpload, UploadError
from runners.auxilium_1_to_3.step_9b_residual_dump import Step9bResidualDump
from runners.auxilium_1_to_3.step_10_verify import Step10Verify, VerificationError


class Aux1To3Stage(str, Enum):
    DECRYPT = "decrypt"
    DUMP = "dump"
    INDEX = "index"
    PROMOTE = "promote"
    PREFLIGHT = "preflight"
    PLAN = "plan"
    UPLOAD = "upload"
    REPORT = "report"
    VERIFY = "verify"


def aux_1_to_3_go(configuration: Configuration, from_stage: Aux1To3Stage, from_dump: str | None) -> None:
    stages = [
        (Aux1To3Stage.DECRYPT,   "S0: file decryption",         lambda: Step0FileDecryption(configuration).go()),
        (Aux1To3Stage.DUMP,      "S1: database dump",           lambda: Step1BDataImport(configuration).go(from_dump) if from_dump
                                                                        else Step1DbDump(configuration).go()),
        (Aux1To3Stage.INDEX,     "S2: index",                   lambda: Step2Index(configuration).go()),
        (Aux1To3Stage.PROMOTE,   "S3: promote properties",      lambda: Step3PromoteProperties(configuration).go()),
        (Aux1To3Stage.PREFLIGHT, "S4: target preflight",        lambda: Step4TargetPreflight(configuration).go()),
        (Aux1To3Stage.PLAN,      "S5: build plan",              lambda: Step5BuildPlan(configuration).go()),
        (Aux1To3Stage.UPLOAD,    "S9: data upload",             lambda: Step9DataUpload(configuration).go()),
        (Aux1To3Stage.REPORT,    "S9b: report",                 lambda: Step9bResidualDump(configuration).go()),
        (Aux1To3Stage.VERIFY,    "S10: verify",                 lambda: Step10Verify(configuration).go()),
    ]
    order = [stage for stage, _, _ in stages]

    print(f"Auxilium 1 -> 3: {configuration.source.describe()}  ->  {configuration.target.describe()}"
          f"{'  (dry run)' if configuration.dry_run else ''}{'  (replace)' if configuration.replace else ''}")

    for stage, label, run in stages[order.index(from_stage):]:
        print(label)
        run()


def main() -> int:
    parser = argparse.ArgumentParser(description="Auxilium data migration tools")
    subparsers = parser.add_subparsers(dest="command", required=True)

    aux1to3 = subparsers.add_parser(
        "aux1-to-3",
        help="Migrate everything from an Auxilium 1 database into an initialised Auxilium|3 database on the MariaDB server",
    )
    aux1to3.add_argument("--source-database", help="Auxilium 1 database name (default: AUX_1_MARIADB_DATABASE)")
    aux1to3.add_argument("--target-database", help="Auxilium|3 database name (default: AUX_3_MARIADB_DATABASE)")
    aux1to3.add_argument("--dry-run", action="store_true", help="Build and report the plan without writing anything")
    aux1to3.add_argument("--replace", action="store_true", help="Delete rows from an earlier migration run before importing again")
    aux1to3.add_argument("--from-stage", type=Aux1To3Stage, choices=list(Aux1To3Stage), default=Aux1To3Stage.DECRYPT, metavar="{" + ",".join(s.value for s in Aux1To3Stage) + "}", help="Resume from this stage, reusing cached output from the earlier ones")
    aux1to3.add_argument("--from-dump", help="Use cache/<name>.json as the Auxilium 1 dump instead of reading the database")
    aux1to3.add_argument("--mapping", help="Mapping file (default: runners/auxilium_1_to_3/mapping.json)")

    args = parser.parse_args()

    try:
        configuration = Configuration.load(
            source_database=args.source_database,
            target_database=args.target_database,
            mapping_file=args.mapping,
            dry_run=args.dry_run,
            replace=args.replace,
        )
        aux_1_to_3_go(configuration, args.from_stage, args.from_dump)
    except (ConfigurationError, MappingError, PreflightError, PlanError, UploadError, VerificationError) as e:
        print(f"\nERROR: {e}", file=sys.stderr)
        return 1
    except pymysql.err.MySQLError as e:
        print(f"\nDATABASE ERROR: {e}", file=sys.stderr)
        return 1

    print("Done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
