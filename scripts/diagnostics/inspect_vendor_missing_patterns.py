"""Inspect missing parser patterns from live vendor labels.

Exports high-frequency labels where parsing still fails:
- unknown/generic threat_class
- unknown/generic family
- RAT-like labels parsed as non-RAT
"""

from __future__ import annotations

from pathlib import Path
import argparse
import sys
from collections import Counter
import pandas as pd
import mysql.connector

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts._bootstrap import prepare_script_runtime  # noqa: E402

prepare_script_runtime(__file__)

from obsidiandroid.common.repo_paths import ensure_repo_src_on_sys_path  # noqa: E402

ensure_repo_src_on_sys_path()

from obsidiandroid.vendors.parsing import (  # noqa: E402
    avast_parser,
    avast_mobile_parser,
    bitdefender_parser,
    bitdefenderfalx_parser,
    ikarus_parser,
    k7gw_parser,
    kaspersky_parser,
    lionic_parser,
    microsoft_parser,
    tencent_parser,
    zonealarm_parser,
    alibaba_parser,
    ahnlab_v3_parser,
    generic_label_parser,
)


OUTPUT_DIR = Path("output") / "diagnostics"
CSV_OUT = OUTPUT_DIR / "vendor_missing_patterns_latest.csv"


PARSER_MAP = {
    "ahnlab_v3": ahnlab_v3_parser.parse_ahnlab_v3_classification,
    "alibaba": alibaba_parser.parse_alibaba_classification,
    "avast": avast_parser.parse_avast_label,
    "avast_mobile": avast_mobile_parser.parse_avast_mobile_label,
    "bitdefender": bitdefender_parser.parse_bitdefender_classification,
    "bitdefenderfalx": bitdefenderfalx_parser.parse_bitdefenderfalx_classification,
    "ikarus": ikarus_parser.parse_ikarus_classification,
    "k7gw": k7gw_parser.parse_k7gw_classification,
    "kaspersky": kaspersky_parser.parse_kaspersky_classification,
    "lionic": lionic_parser.parse_lionic_classification,
    "microsoft": microsoft_parser.parse_microsoft_classification,
    "tencent": tencent_parser.parse_tencent_classification,
    "zonealarm": zonealarm_parser.parse_zonealarm_classification,
    "drweb": generic_label_parser.parse_generic_classification,
    "eset_nod32": generic_label_parser.parse_generic_classification,
    "f_secure": generic_label_parser.parse_generic_classification,
    "fortinet": generic_label_parser.parse_generic_classification,
    "avira": generic_label_parser.parse_generic_classification,
    "sophos": generic_label_parser.parse_generic_classification,
}


def _collect_vendor_labels(cur, vendor_col: str) -> list[str]:
    cur.execute(
        f"""
        SELECT {vendor_col}
        FROM virustotal_sample_vendor_engine_verdicts
        WHERE {vendor_col} IS NOT NULL
          AND TRIM({vendor_col}) <> ''
          AND LOWER(TRIM({vendor_col})) NOT IN ('none', 'null', 'n/a')
        """
    )
    return [row[0] for row in cur.fetchall()]


def run_inspection(option_file: Path, database: str) -> pd.DataFrame:
    from scripts.core_migration.explicit_rehearsal_target import require_explicit_rehearsal_transport

    if not option_file.is_file() or option_file.stat().st_mode & 0o077:
        raise PermissionError("a private client option file is required")
    if not database.strip():
        raise ValueError("an explicit database schema is required")
    require_explicit_rehearsal_transport(option_file)
    conn = mysql.connector.connect(option_files=str(option_file), database=database, autocommit=False)
    cur = conn.cursor()
    cur.execute("SET SESSION TRANSACTION READ ONLY")

    rows: list[dict] = []
    for vendor, parser in PARSER_MAP.items():
        labels = _collect_vendor_labels(cur, vendor)
        unknown_threat = Counter()
        unknown_family = Counter()
        rat_missed = Counter()

        for label in labels:
            parsed = parser(label)
            parsed_dict = parsed.to_dict() if hasattr(parsed, "to_dict") else parsed
            threat = str(parsed_dict.get("threat_class", "unknown")).strip().lower()
            family = str(parsed_dict.get("family", "unknown")).strip().lower()

            if threat in {"unknown", "generic", ""}:
                unknown_threat[label] += 1
            if family in {"unknown", "generic", "agent", "malware", ""}:
                unknown_family[label] += 1
            if (
                any(tok in str(label).lower() for tok in ["rat", "androrat", "realrat", "xrat", "gravityrat", "remote-access"])
                and threat != "rat"
            ):
                rat_missed[label] += 1

        for category, counter in (
            ("unknown_threat", unknown_threat),
            ("unknown_family", unknown_family),
            ("rat_missed", rat_missed),
        ):
            for label, count in counter.most_common(30):
                rows.append(
                    {
                        "vendor": vendor,
                        "category": category,
                        "count": int(count),
                        "label": label,
                    }
                )

    cur.close()
    conn.close()

    df = pd.DataFrame(rows)
    if not df.empty:
        df.sort_values(["vendor", "category", "count"], ascending=[True, True, False], inplace=True)
        df.reset_index(drop=True, inplace=True)
    return df


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--option-file", required=True, type=Path)
    parser.add_argument("--database", required=True)
    args = parser.parse_args()
    df = run_inspection(args.option_file, args.database)
    if df.empty:
        print("[WARN] No missing-pattern rows generated.")
        return 1
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    df.to_csv(CSV_OUT, index=False)
    print(f"[OK] Exported: {CSV_OUT}")
    print(df.head(20).to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
