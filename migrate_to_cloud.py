import os
import sys

import mysql.connector

import db

# Copies all OSMS data from your local XAMPP database into the cloud database.
#
#   1. Put your cloud settings in .env (or set DATABASE_URL).
#   2. python setup_db.py            (creates the empty tables in the cloud)
#   3. python migrate_to_cloud.py    (copies your data)
#
# The "from" side is your local XAMPP database. If yours is not the XAMPP default, set:
#   SRC_DB_HOST, SRC_DB_PORT, SRC_DB_USER, SRC_DB_PASSWORD, SRC_DB_NAME
# Your local database is only read. It is never changed.
#
# Add --replace to wipe the cloud tables first (it asks you to confirm).

# Parents first, so records that point to other records are copied after the ones they point to.
TABLE_ORDER = [
    "roles", "departments", "employees", "users",
    "supply_categories", "units", "supplies",
    "suppliers", "supplier_supplies",
    "supply_receipts", "receipt_items",
    "inventory", "inventory_transactions", "stock_adjustments", "physical_counts",
    "supply_requests", "request_items",
    "approval_levels", "approvals",
    "issuances", "issuance_items",
    "notifications", "audit_logs",
]

# setup_db.py already put these starter rows in the cloud, so they may be there before the copy.
SEEDED_TABLES = ("roles", "approval_levels")
BATCH_SIZE = 500


def source_config():
    return {
        "host": os.getenv("SRC_DB_HOST", "127.0.0.1"),
        "port": int(os.getenv("SRC_DB_PORT", "3306")),
        "user": os.getenv("SRC_DB_USER", "root"),
        "password": os.getenv("SRC_DB_PASSWORD", ""),
        "database": os.getenv("SRC_DB_NAME", "osms_db"),
        "connect_timeout": 5,
    }


def table_names(cursor):
    cursor.execute("SHOW TABLES")
    return {row[0] for row in cursor.fetchall()}


def column_names(cursor, table):
    cursor.execute(f"SHOW COLUMNS FROM `{table}`")
    return [row[0] for row in cursor.fetchall()]


def row_count(cursor, table):
    cursor.execute(f"SELECT COUNT(*) FROM `{table}`")
    return cursor.fetchone()[0]


def main():
    replace = "--replace" in sys.argv
    src_cfg = source_config()
    dst_cfg = db.get_connection_config()

    if (src_cfg["host"], src_cfg["port"], src_cfg["database"]) == (dst_cfg["host"], dst_cfg["port"], dst_cfg["database"]):
        print("FAILED: the 'from' and 'to' databases are the same one, so there is nothing to copy.")
        print("Your cloud settings are not being picked up. Check that .env (or DATABASE_URL) points to the cloud database.")
        sys.exit(1)

    try:
        src = mysql.connector.connect(**src_cfg)
    except mysql.connector.Error as exc:
        print(f"FAILED: could not open your local database at {src_cfg['host']}:{src_cfg['port']} "
              f"(database '{src_cfg['database']}'). Is XAMPP's MySQL started? MySQL said: {exc}")
        sys.exit(1)
    try:
        dst = db.get_connection()
    except RuntimeError as problem:
        print("FAILED:", problem)
        sys.exit(1)

    src_cur = src.cursor()
    dst_cur = dst.cursor()
    print(f"From: {src_cfg['host']}:{src_cfg['port']} / {src_cfg['database']}")
    print(f"To:   {dst_cfg['host']}:{dst_cfg['port']} / {dst_cfg['database']}")

    src_tables = table_names(src_cur)
    dst_tables = table_names(dst_cur)
    missing = [t for t in TABLE_ORDER if t not in dst_tables]
    if missing:
        print("FAILED: the cloud database does not have these tables yet: " + ", ".join(missing))
        print("Run  python setup_db.py  first, then run this again.")
        sys.exit(1)

    # Never mix copied data with records that are already in the cloud.
    not_empty = [t for t in TABLE_ORDER if t not in SEEDED_TABLES and row_count(dst_cur, t) > 0]
    if not_empty and not replace:
        print("STOPPED: the cloud database already has data in: " + ", ".join(not_empty))
        print("Nothing was copied. To wipe the cloud tables and copy again, run:  python migrate_to_cloud.py --replace")
        sys.exit(1)

    if replace:
        print(f"WARNING: this will permanently DELETE all rows in the cloud database '{dst_cfg['database']}' before copying.")
        answer = input(f"Type the cloud database name ({dst_cfg['database']}) to confirm: ").strip()
        if answer != dst_cfg["database"]:
            print("Cancelled. Nothing was changed.")
            sys.exit(0)

    # Copy in one go with foreign key checks off (the same thing mysqldump does), then check the result.
    dst_cur.execute("SET FOREIGN_KEY_CHECKS = 0")
    for table in reversed(TABLE_ORDER):
        if replace or table in SEEDED_TABLES:
            dst_cur.execute(f"DELETE FROM `{table}`")
    dst.commit()

    copied = {}
    for table in TABLE_ORDER:
        if table not in src_tables:
            print(f"  {table}: not in your local database, skipped")
            continue
        src_cur.execute(f"SELECT * FROM `{table}`")
        src_columns = list(src_cur.column_names)
        dst_columns = column_names(dst_cur, table)
        columns = [c for c in src_columns if c in dst_columns]
        left_out = [c for c in src_columns if c not in dst_columns]
        if left_out:
            print(f"  {table}: columns not in the cloud table were left out: {', '.join(left_out)}")
        positions = [src_columns.index(c) for c in columns]
        insert = (f"INSERT INTO `{table}` (" + ", ".join(f"`{c}`" for c in columns) + ") VALUES ("
                  + ", ".join(["%s"] * len(columns)) + ")")
        total = 0
        while True:
            rows = src_cur.fetchmany(BATCH_SIZE)
            if not rows:
                break
            dst_cur.executemany(insert, [tuple(row[i] for i in positions) for row in rows])
            total += len(rows)
        dst.commit()
        copied[table] = total
        print(f"  {table}: copied {total} rows")

    dst_cur.execute("SET FOREIGN_KEY_CHECKS = 1")

    # Check that every table now has as many rows in the cloud as it has locally.
    problems = []
    for table, total in copied.items():
        in_cloud = row_count(dst_cur, table)
        if in_cloud != total:
            problems.append(f"{table}: local {total}, cloud {in_cloud}")
    src.close()
    dst.close()

    if problems:
        print("PROBLEM: row counts do not match: " + "; ".join(problems))
        sys.exit(1)
    print(f"OK: copied {sum(copied.values())} rows in {len(copied)} tables, and the row counts match.")


if __name__ == "__main__":
    main() 