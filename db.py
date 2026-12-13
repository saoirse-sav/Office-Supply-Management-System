import os
import socket
import sys
import time
from urllib.parse import parse_qs, unquote, urlparse

import mysql.connector
from mysql.connector import errorcode

# Optional: if python-dotenv is installed, settings can live in a ".env" file
# next to this script (see .env.example). Real environment variables always win.
try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

# ---------------------------------------------------------------------------
# Database settings.
#
# With NO settings at all, this behaves exactly like before: XAMPP on this
# computer, user root, no password, database osms_db.
#
# To use a cloud database (TiDB Cloud, Aiven, any MySQL-compatible host) set
# ONE variable:
#     DATABASE_URL=mysql://USER:PASSWORD@HOST:PORT/DATABASE
# or set the separate ones:
#     DB_HOST, DB_PORT, DB_USER, DB_PASSWORD, DB_NAME
# Separate variables win over the same part of DATABASE_URL.
#
# Extra (all optional):
#     DB_SSL            true / false. Default: on for any host that is not this
#                       computer, off for XAMPP on this computer.
#     DB_SSL_CA         path to the provider's CA file. Default: the CA list that
#                       ships with the "certifi" package.
#     DB_TIMEZONE       time zone the database should use for NOW() and CURDATE(),
#                       such as +08:00. Default: +08:00 (Philippines) for cloud
#                       hosts, and the database's own setting for local XAMPP.
#     DB_CONNECT_TIMEOUT  seconds to wait for a connection (default 5 local, 10 cloud).
# ---------------------------------------------------------------------------
DEFAULT_PORT = 3306
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
DEFAULT_CLOUD_TIMEZONE = "+08:00"  # Philippines, no daylight saving

# XAMPP's MySQL/MariaDB is sometimes moved to another port when 3306 is already
# taken (for example by a separate MySQL installation). If no port is set
# and 3306 refuses the connection on this computer, these ports are tried automatically.
FALLBACK_PORTS = (3307, 3308, 3310)

# How many times to try before giving up, and the pause between tries.
# This covers the few seconds right after you press "Start" in XAMPP,
# and a cloud database that is waking up.
CONNECT_ATTEMPTS = 3
RETRY_DELAY_SECONDS = 1

# Errors that mean "could not reach the server (yet)", so trying again can help.
RETRYABLE_ERRORS = (
    errorcode.CR_CONN_HOST_ERROR,
    errorcode.CR_CONNECTION_ERROR,
    errorcode.CR_SERVER_LOST,
)

# Remembers a working fallback port so later requests do not search again.
_working_port = None


def _truthy(text):
    return str(text).strip().lower() in ("1", "true", "yes", "on", "required", "verify_ca", "verify_identity")


def _url_settings():
    # Reads DATABASE_URL (if set) and returns the parts it contains.
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        return {}
    parsed = urlparse(url)
    if parsed.scheme not in ("mysql", "mysql+mysqlconnector", "mysql+pymysql", "mariadb"):
        raise RuntimeError(
            "DATABASE_URL must look like mysql://USER:PASSWORD@HOST:PORT/DATABASE "
            "(special characters in the password must be written like %40 for @)."
        )
    settings = {}
    if parsed.hostname:
        settings["host"] = parsed.hostname
    try:
        if parsed.port:
            settings["port"] = parsed.port
    except ValueError:
        raise RuntimeError("DATABASE_URL has an invalid port number.") from None
    if parsed.username is not None:
        settings["user"] = unquote(parsed.username)
    if parsed.password is not None:
        settings["password"] = unquote(parsed.password)
    name = parsed.path.lstrip("/")
    if name:
        settings["database"] = unquote(name)
    query = parse_qs(parsed.query)
    if "ssl" in query:
        settings["ssl"] = _truthy(query["ssl"][0])
    for key in ("ssl-mode", "ssl_mode"):
        if key in query:
            # Providers write things like ?ssl-mode=REQUIRED. Anything except DISABLED means "use TLS".
            settings["ssl"] = query[key][0].strip().lower() not in ("disabled", "disable", "false", "0")
    return settings


def _setting(env_name, url_settings, url_key, default, allow_empty=False):
    # A separate DB_* variable wins, then DATABASE_URL, then the default.
    value = os.environ.get(env_name)
    if value is not None and (value != "" or allow_empty):
        return value
    if url_key in url_settings:
        return url_settings[url_key]
    return default


def _ca_bundle_path():
    explicit = os.getenv("DB_SSL_CA", "").strip()
    if explicit:
        return explicit
    try:
        import certifi

        return certifi.where()
    except ImportError:
        pass
    for path in ("/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt", "/etc/ssl/cert.pem"):
        if os.path.isfile(path):
            return path
    raise RuntimeError(
        "Could not find a list of trusted CA certificates for the secure (TLS) connection. "
        "Run: pip install certifi   (or set DB_SSL_CA to the CA file from your database provider)."
    )


def is_local_host(host):
    return host in LOCAL_HOSTS


def get_connection_config(with_database=True):
    url = _url_settings()
    host = _setting("DB_HOST", url, "host", "127.0.0.1")
    local = is_local_host(host)

    port_setting = _setting("DB_PORT", url, "port", None)
    if port_setting is not None:
        port = int(port_setting)
    elif _working_port is not None:
        port = _working_port
    else:
        port = DEFAULT_PORT

    timeout_setting = os.getenv("DB_CONNECT_TIMEOUT", "").strip()
    config = {
        "host": host,
        "port": port,
        "user": _setting("DB_USER", url, "user", "root"),
        "password": _setting("DB_PASSWORD", url, "password", "", allow_empty=True),
        "connect_timeout": int(timeout_setting) if timeout_setting else (5 if local else 10),
        # Changes are saved only when the code calls conn.commit(). If something fails
        # half-way (for example the internet drops), nothing is saved by accident.
        "autocommit": False,
    }
    if with_database:
        config["database"] = _setting("DB_NAME", url, "database", "osms_db")

    ssl_choice = os.getenv("DB_SSL", "").strip()
    if ssl_choice:
        use_ssl = _truthy(ssl_choice)
    elif "ssl" in url:
        use_ssl = url["ssl"]
    else:
        use_ssl = not local
    if use_ssl:
        config["ssl_ca"] = _ca_bundle_path()
        config["ssl_verify_cert"] = True
        config["ssl_verify_identity"] = True
        config["use_pure"] = True
    elif not local or ssl_choice:
        config["ssl_disabled"] = True

    timezone = os.environ.get("DB_TIMEZONE")
    if timezone is None:
        timezone = "" if local else DEFAULT_CLOUD_TIMEZONE
    if timezone.strip():
        config["time_zone"] = timezone.strip()
    return config


def _port_is_open(host, port):
    # True if something is listening on host:port (quick check, 1 second max).
    try:
        with socket.create_connection((host, port), timeout=1):
            return True
    except OSError:
        return False


def _explain(exc, config):
    # Turns a MySQL error into a message that says what to do next.
    where = f"{config['host']}:{config['port']}"
    errno = getattr(exc, "errno", None)
    local = is_local_host(config["host"])
    database = config.get("database", "(none)")

    if errno in (errorcode.CR_CONN_HOST_ERROR, errorcode.CR_CONNECTION_ERROR) and local:
        hint = (
            f"Nothing is accepting connections at {where}, so MySQL/MariaDB is not running there. "
            "Fix: open the XAMPP Control Panel and click Start next to MySQL "
            "(wait until its name turns green and a port number shows). "
            "If it stops again right away, click Logs > mysql_error.log to see why. "
            "If XAMPP shows a port other than 3306 (for example 3307), set DB_PORT to that number."
        )
    elif errno in (errorcode.CR_CONN_HOST_ERROR, errorcode.CR_CONNECTION_ERROR, errorcode.CR_SERVER_LOST):
        hint = (
            f"Could not reach the cloud database at {where}. "
            "Check DB_HOST / DB_PORT (or DATABASE_URL), that the database cluster is running, "
            "and that your provider allows connections from this computer or from Render "
            "(look for an 'IP access list' or 'allowed IPs' setting in the provider's dashboard)."
        )
    elif errno == errorcode.ER_ACCESS_DENIED_ERROR and local:
        hint = (
            f"MySQL is running, but it rejected the login for user '{config['user']}'. "
            "Check DB_USER and DB_PASSWORD (XAMPP's default is user 'root' with an empty password)."
        )
    elif errno == errorcode.ER_ACCESS_DENIED_ERROR:
        hint = (
            f"The database rejected the login for user '{config['user']}'. "
            "Check the user name and password. Some providers (TiDB Cloud) need a prefix in front of the "
            "user name, such as abc123.root. In DATABASE_URL, special characters in the password must be "
            "written as %XX codes (for example @ becomes %40)."
        )
    elif errno == errorcode.ER_BAD_DB_ERROR and local:
        hint = (
            f"MySQL is running, but the database '{database}' does not exist. "
            "Run  python setup_db.py  to create it, or open http://localhost/phpmyadmin "
            "and import your osms_db .sql file, or set DB_NAME to the correct name."
        )
    elif errno == errorcode.ER_BAD_DB_ERROR:
        hint = (
            f"The server is reachable, but the database '{database}' does not exist there. "
            "Use the database name your provider gave you (TiDB Cloud starts with one called 'test'), "
            "set it in DB_NAME or at the end of DATABASE_URL, then run  python setup_db.py."
        )
    elif errno == errorcode.ER_HOST_NOT_PRIVILEGED:
        hint = f"The server is running, but user '{config['user']}' is not allowed to connect from this host."
    elif errno == errorcode.CR_SSL_CONNECTION_ERROR or "ssl" in str(exc).lower() or "certificate" in str(exc).lower():
        hint = (
            "The secure (TLS) connection could not be set up. Cloud databases need it. "
            "If your provider gave you a CA certificate file, set DB_SSL_CA to its path. "
            "Run  pip install certifi  if that package is missing. "
            "Use DB_SSL=false only for a database that has no TLS."
        )
    elif local:
        hint = "Make sure the XAMPP MySQL/MariaDB service is running and the user has access for that host."
    else:
        hint = "Check the connection settings (DATABASE_URL or DB_HOST, DB_PORT, DB_USER, DB_PASSWORD, DB_NAME)."

    return (
        "Could not connect to the MySQL server at "
        f"{where} as '{config['user']}' "
        f"(database '{database}'). "
        f"{hint} "
        f"MySQL said: {exc}"
    )


def _try_fallback_ports(config):
    # Looks for MySQL on the usual alternative XAMPP ports. Returns a connection or None.
    global _working_port
    if os.getenv("DB_PORT") or "port" in _url_settings():
        return None  # The user chose a port on purpose, so never second-guess it.
    if not is_local_host(config["host"]):
        return None  # Alternative XAMPP ports only make sense on this computer.
    for port in FALLBACK_PORTS:
        if not _port_is_open(config["host"], port):
            continue
        try:
            conn = mysql.connector.connect(**{**config, "port": port})
        except mysql.connector.Error:
            continue
        _working_port = port
        return conn
    return None


def get_connection(with_database=True):
    # with_database=False connects to the server only (setup_db.py uses it, because the
    # database may not exist yet).
    config = get_connection_config(with_database)
    last_error = None

    for attempt in range(CONNECT_ATTEMPTS):
        try:
            return mysql.connector.connect(**config)
        except mysql.connector.Error as exc:
            last_error = exc
            # Only "server not reachable" errors are worth retrying.
            if getattr(exc, "errno", None) not in RETRYABLE_ERRORS:
                break
            if attempt < CONNECT_ATTEMPTS - 1:
                time.sleep(RETRY_DELAY_SECONDS)

    # Port 3306 refused us: see whether XAMPP is running on another port.
    if getattr(last_error, "errno", None) in RETRYABLE_ERRORS:
        conn = _try_fallback_ports(config)
        if conn is not None:
            return conn

    raise RuntimeError(_explain(last_error, config)) from last_error


def is_tidb(connection):
    # TiDB Cloud speaks the MySQL protocol, but a few things differ (see setup_db.py).
    cursor = connection.cursor()
    try:
        cursor.execute("SELECT VERSION()")
        return "tidb" in str(cursor.fetchone()[0]).lower()
    finally:
        cursor.close()


if __name__ == "__main__":
    # Run "python db.py" to test the database connection without starting Flask.
    try:
        connection = get_connection()
        cursor = connection.cursor()
        cursor.execute("SELECT DATABASE(), VERSION(), @@session.time_zone, NOW()")
        database_name, server_version, time_zone, server_now = cursor.fetchone()
        cursor.close()
        connection.close()
        used = get_connection_config()
        secure = "yes" if "ssl_ca" in used else "no"
        print(f"OK: connected to '{database_name}' on {used['host']}:{used['port']} (server version {server_version}).")
        print(f"Secure (TLS) connection: {secure}. Database time zone: {time_zone}. Database time now: {server_now}.")
    except RuntimeError as problem:
        print("FAILED:", problem)
        sys.exit(1)