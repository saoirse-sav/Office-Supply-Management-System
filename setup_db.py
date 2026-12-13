import os
import sys

import mysql.connector

import db

# The schema file lives inside the project, next to this script:
#   C:\osms-python\database\osms_full_schema.sql
SCHEMA_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "database", "osms_full_schema.sql")


def read_statements(path):
    # Reads the .sql file and returns a list of single SQL statements.
    with open(path, encoding="utf-8") as sql_file:
        lines = [line for line in sql_file if not line.strip().startswith("--")]
    return [part.strip() for part in "".join(lines).split(";") if part.strip()]


def is_database_statement(statement):
    # The schema file starts with CREATE DATABASE osms_db and USE osms_db.
    # Those are skipped here, because this script uses the database name from your settings
    # (DB_NAME or DATABASE_URL). That is what makes it work on a cloud database,
    # where the database already exists under a name chosen by the provider.
    words = statement.upper().split()
    if not words:
        return False
    return words[0] == "USE" or words[:2] in (["CREATE", "DATABASE"], ["CREATE", "SCHEMA"])


def list_tables(cursor):
    cursor.execute("SHOW TABLES")
    return [row[0] for row in cursor.fetchall()]


def make_ids_sequential_on_tidb(connection, cursor, tables):
    # TiDB (the usual free cloud MySQL) hands out AUTO_INCREMENT ids in separate batches per
    # server, so ids can jump and arrive out of order. OSMS sorts history by id and builds
    # issuance numbers from the highest id, so it needs ids that only go up. AUTO_ID_CACHE = 1
    # gives MySQL-style ids. Plain MySQL / XAMPP does not need (or understand) this.
    if not db.is_tidb(connection):
        return
    print("TiDB detected: making ids increase in order (AUTO_ID_CACHE = 1) ...")
    for table in tables:
        try:
            cursor.execute(f"ALTER TABLE `{table}` AUTO_ID_CACHE = 1")
        except mysql.connector.Error as exc:
            print(f"WARNING: could not set AUTO_ID_CACHE on '{table}': {exc}")
            print("The tables are still created. Without this setting, record ids on TiDB may skip or arrive out of order,")
            print("so history lists can look shuffled. You can run  ALTER TABLE <table> AUTO_ID_CACHE = 1  yourself later.")
            return


def main():
    reset = "--reset" in sys.argv

    if not os.path.isfile(SCHEMA_FILE):
        print(f"FAILED: schema file not found: {SCHEMA_FILE}")
        sys.exit(1)

    config = db.get_connection_config()
    database_name = config["database"]

    # Connect to the server first, without choosing a database, because it may not exist yet.
    try:
        conn = db.get_connection(with_database=False)
    except RuntimeError as problem:
        print("FAILED:", problem)
        sys.exit(1)
    cursor = conn.cursor()

    # Create the database if we are allowed to. Cloud accounts often are not allowed to,
    # and that is fine when the database already exists.
    try:
        cursor.execute(f"CREATE DATABASE IF NOT EXISTS `{database_name}` CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci")
    except mysql.connector.Error:
        pass
    try:
        cursor.execute(f"USE `{database_name}`")
    except mysql.connector.Error as exc:
        print(
            f"FAILED: the database '{database_name}' does not exist and this account cannot create it, or it cannot use it. "
            "Create it in your provider's dashboard, or set DB_NAME (or the end of DATABASE_URL) to a database that exists, "
            f"then run this again. MySQL said: {exc}"
        )
        conn.close()
        sys.exit(1)

    if reset:
        print(f"WARNING: this will permanently DELETE every table and all data inside the database '{database_name}'.")
        answer = input(f"Type the database name ({database_name}) to confirm: ").strip()
        if answer != database_name:
            print("Cancelled. Nothing was deleted.")
            conn.close()
            sys.exit(0)
        # Drops the tables, not the whole database, so it also works where the database
        # was created for you and cannot be dropped.
        cursor.execute("SET FOREIGN_KEY_CHECKS = 0")
        for table in list_tables(cursor):
            cursor.execute(f"DROP TABLE IF EXISTS `{table}`")
        cursor.execute("SET FOREIGN_KEY_CHECKS = 1")
        print(f"Deleted all tables in '{database_name}'.")

    tables_before = set(list_tables(cursor))
    for statement in read_statements(SCHEMA_FILE):
        if is_database_statement(statement):
            continue
        cursor.execute(statement)
    conn.commit()

    tables = list_tables(cursor)
    # Only tables created by this run are changed, so running this script again is harmless.
    make_ids_sequential_on_tidb(conn, cursor, [t for t in tables if t not in tables_before])

    cursor.execute("SELECT COUNT(*) FROM roles")
    role_count = cursor.fetchone()[0]
    cursor.execute("SELECT COUNT(*) FROM approval_levels")
    level_count = cursor.fetchone()[0]
    conn.commit()
    conn.close()

    print(f"OK: database '{database_name}' on {config['host']} is ready with {len(tables)} tables "
          f"({role_count} roles, {level_count} approval levels).")
    print("Next: run  python db.py  to test, then  python create_admin.py  to make your first login, "
          "then  python app.py  to start the app.")


if __name__ == "__main__":
    main()