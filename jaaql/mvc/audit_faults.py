"""
Whether the nightly purge of old records runs (docker/audit_purge.sh, audit.purge_expired in jaaql/scripts/audit_trail.sql), which keeps the
promise that error reports go after 180 days and the audit trail after 24 months. Each application's database says so itself, in audit.fault.
/internal/deep-health answers 503 with its causes, and a box nobody asks for its deep health tells Sentinel once a day: until 5.3.43 nothing
read the purge's result, and one that had stopped on 23 November 2026 was found by chance on 14 December
"""
from jaaql.constants import KEY__database, ROLE__dba
from jaaql.db.db_utils import execute_supplied_statement
from jaaql.interpreter.interpret_jaaql import KEY_query
from jaaql.mvc.jaaql_database_rights import report_to_sentinel
from jaaql.utilities import slow_queries

# Not one a removed application left behind
QUERY__databases = "SELECT DISTINCT S.database FROM application_schema S INNER JOIN pg_database D ON D.datname = S.database ORDER BY S.database"
QUERY__has_faults = "SELECT to_regclass('audit.fault') IS NOT NULL AS has_faults"
QUERY__faults = "SELECT cause FROM audit.fault"
SENTINEL__source = "jaaql-audit-purge@"
LINE__where = "The purge's lines are in log/audit_purge.log, its last errors in audit.setting of the application's database"
# After the night's run at 03:17
HOUR__daily_report = 9


def audit_faults(model) -> list:
    causes = set()
    for row in execute_supplied_statement(model.jaaql_lookup_connection, QUERY__databases, as_objects=True):
        def ask(query):
            return model.submit({KEY_query: query, KEY__database: row[KEY__database]}, ROLE__dba, as_objects=True, server_authored_query=True)

        if ask(QUERY__has_faults)[0]["has_faults"]:
            causes.update(fault["cause"] for fault in ask(QUERY__faults))
    return sorted(causes)


def report_audit_faults(model, now):
    """
    Called by the container's cron once a minute: at HOUR__daily_report whatever is wrong goes to Sentinel. Never raises, as the cron jobs of
    the applications start in the same request
    """
    if (now.hour, now.minute) != (HOUR__daily_report, 0):
        return
    try:
        causes = audit_faults(model)
        if causes:
            print("Audit trail: " + "; ".join(causes))
            report_to_sentinel(SENTINEL__source, "Audit trail: " + "; ".join(causes), [LINE__where])
    except Exception as ex:
        print("Audit trail: audit.fault could not be read (%s)" % slow_queries.loggable(ex))
