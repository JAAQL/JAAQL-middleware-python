import json

from psycopg import OperationalError

from jaaql.constants import SQLStateJaaql
from jaaql.exceptions.http_status_exception import JaaqlInterpretableHandledError
from jaaql.utilities.statement_position import message_of


class AccountAlreadyExists(JaaqlInterpretableHandledError):
    # The account a request asks for (/accounts, /accounts/batch) exists already, or the role it would attach as does: the request's conflict
    # with what exists, the client's (409). column_name names what it shares with what exists: the role (id), the username, the identity
    # provider's user (sub)
    def __init__(self, message="A user like this already exists", column_name="sub", descriptor=None):
        super().__init__(
            error_code=1001,
            http_response_code=409,
            table_name="account",
            message=message,
            column_name=column_name,
            _set=None,
            index=None,
            descriptor=descriptor
        )


class RequestConflict(JaaqlInterpretableHandledError):
    # A request that would create something twice, or something that exists already: the client's (409)
    def __init__(self, message, table_name=None, column_name=None, descriptor=None):
        super().__init__(
            error_code=1027,
            http_response_code=409,
            table_name=table_name,
            message=message,
            column_name=column_name,
            _set=None,
            index=None,
            descriptor=descriptor
        )


class RequestForbidden(JaaqlInterpretableHandledError):
    # A request JAAQL refuses to carry out, as it is not allowed (a query sent from where no query may be sent): the client's (403)
    def __init__(self, message, descriptor=None):
        super().__init__(
            error_code=1028,
            http_response_code=403,
            table_name=None,
            message=message,
            column_name=None,
            _set=None,
            index=None,
            descriptor=descriptor
        )


class DatabaseOperationalError(JaaqlInterpretableHandledError):
    def __init__(self, message, descriptor=None):
        super().__init__(
            error_code=1002,
            http_response_code=422,
            table_name=None,
            message=message,
            column_name=None,
            _set=None,
            index=None,
            descriptor=descriptor
        )


class HandledProcedureError(JaaqlInterpretableHandledError):
    def __init__(self, message, index, table_name, column_name=None, descriptor=None):
        super().__init__(
            error_code=1003,
            http_response_code=422,
            table_name=table_name,
            message=message,
            column_name=column_name,
            _set=None,
            index=index,
            descriptor=descriptor
        )


def handled_records_in_detail(detail):
    # The error records of a handled error in DETAIL, as raise_jaaql_handled_query_exception gives them to JAAQL's connections
    # (CONN_OPTIONS__handled_error_detail); None when DETAIL holds none (a database generated before, a procedure's own DETAIL)
    if not detail:
        return None
    try:
        records = json.loads(detail)
    except Exception:
        return None
    return records if isinstance(records, list) else None


def handled_procedure_error_from_raise(ex):
    # A JQ000 raise carries a JSON array of error records, whether it surfaced during its statement or at
    # COMMIT from a deferred trigger; one that does not is left to the caller as an unhandled error. The records are in DETAIL,
    # or, from a database generated before or a procedure that raises them itself, in the message
    diag = getattr(ex, "diag", None)
    if diag is None or diag.sqlstate != SQLStateJaaql:
        return None
    records = handled_records_in_detail(diag.message_detail)
    if records is not None:
        return HandledProcedureError(message=None, index=None, table_name=None, descriptor=records)
    try:
        descriptor = json.loads(diag.message_primary)
    except Exception:
        # Not JSON, or JSON the parser cannot take (nested past its recursion limit, a RecursionError): whoever raised it, the
        # answer is the unhandled error, never an exception out of the code answering it
        return None
    return HandledProcedureError(message=None, index=None, table_name=None, descriptor=descriptor)


class UnhandledQueryError(JaaqlInterpretableHandledError):
    def __init__(self, message, _set, table_name=None, column_name=None, descriptor=None):
        super().__init__(
            error_code=1004,
            http_response_code=422,
            table_name=table_name,
            message=message,
            column_name=column_name,
            _set=_set,
            index=None,
            descriptor=descriptor
        )


class UnhandledProcedureError(JaaqlInterpretableHandledError):
    def __init__(self, message, table_name=None, column_name=None, descriptor=None):
        super().__init__(
            error_code=1005,
            http_response_code=422,
            table_name=table_name,
            message=message,
            column_name=column_name,
            _set=None,
            index=None,
            descriptor=descriptor
        )


def database_error_descriptor(ex):
    # The diagnostics of a psycopg error. One raised client side (a lost connection, a NUL byte in a parameter) has no SQLSTATE
    sqlstate = ex.diag.sqlstate
    return {
        "class": None if sqlstate is None else sqlstate[0:2],
        "constraint_name": ex.diag.constraint_name,
        "context": ex.diag.context,
        "datatype_name": ex.diag.datatype_name,
        "message_detail": ex.diag.message_detail,
        "message_primary": ex.diag.message_primary,
        "message_hint": ex.diag.message_hint,
        "schema_name": ex.diag.schema_name,
        "severity": ex.diag.severity,
        "sqlstate": sqlstate
    }


def handled_error_from_database_error(ex, query_set):
    # The error a request answers with for a psycopg error, whether its statement raised it or its COMMIT did (a deferred
    # constraint). query_set is the key of the request's query set the error is attributed to; "_jaaql_procedure" is /call-proc's
    if isinstance(ex, OperationalError):
        return DatabaseOperationalError(message=str(ex), descriptor=database_error_descriptor(ex))
    handled = handled_procedure_error_from_raise(ex)
    if handled is not None:
        return handled
    if query_set == "_jaaql_procedure":
        return UnhandledProcedureError(message=str(ex), table_name=ex.diag.table_name, column_name=ex.diag.column_name,
                                       descriptor=database_error_descriptor(ex))
    # message_of: a frame query's check shows the query's own line where the error is (jaaql/utilities/statement_position.py)
    return UnhandledQueryError(message=message_of(ex), _set=query_set, table_name=ex.diag.table_name, column_name=ex.diag.column_name,
                               descriptor=database_error_descriptor(ex))


class AccountAlreadyConfirmed(JaaqlInterpretableHandledError):
    def __init__(self, descriptor=None):
        super().__init__(
            error_code=1006,
            http_response_code=422,
            table_name="security_event",
            message="Your account is already confirmed. You cannot request another confirmation.",
            column_name="finish_timestamp",
            _set=None,
            index=None,
            descriptor=descriptor
        )


class PasswordAlreadyUsedBefore(JaaqlInterpretableHandledError):
    def __init__(self, descriptor=None):
        super().__init__(
            error_code=1007,
            http_response_code=422,
            table_name="account_password",
            message="You have used this password with your account before. Please enter a password you have never used.",
            column_name="hash",
            _set=None,
            index=None,
            descriptor=descriptor
        )


class TooManySignUpConfirmationRequests(JaaqlInterpretableHandledError):
    def __init__(self, descriptor=None):
        super().__init__(
            error_code=1008,
            http_response_code=422,
            table_name="email_template",
            message="You have made too many requests for sign up confirmation in the past 24 hours. Please wait",
            column_name="type",
            _set=None,
            index=None,
            descriptor=descriptor
        )


class UserUnauthorized(JaaqlInterpretableHandledError):
    def __init__(self, descriptor=None, message="You are not permitted to access this resource"):
        super().__init__(
            error_code=1009,
            http_response_code=401,
            table_name=None,
            message=message,
            column_name=None,
            _set=None,
            index=None,
            descriptor=descriptor
        )


class EmailConfirmationRequired(JaaqlInterpretableHandledError):
    def __init__(self, descriptor=None):
        super().__init__(
            error_code=1010,
            http_response_code=403,
            table_name=None,
            message="Your email confirmation grace period has expired. Please confirm your email to continue.",
            column_name=None,
            _set=None,
            index=None,
            descriptor=descriptor
        )


class UnhandledJaaqlServerError(JaaqlInterpretableHandledError):
    def __init__(self, descriptor=None):
        super().__init__(
            error_code=1099,
            http_response_code=500,
            table_name=None,
            message="An unhandled exception has occurred with JAAQL.",
            column_name=None,
            _set=None,
            index=None,
            descriptor=descriptor
        )


class SingletonExpected(JaaqlInterpretableHandledError):
    def __init__(self, _set, descriptor=None):
        super().__init__(
            error_code=1011,
            http_response_code=422,
            table_name=None,
            message="A singleton was requested but this set does not contain exactly one row",
            column_name=None,
            _set=_set,
            index=None,
            descriptor=descriptor
        )


class NotYetInstalled(JaaqlInterpretableHandledError):
    def __init__(self, descriptor=None):
        super().__init__(
            error_code=1012,
            http_response_code=422,
            table_name=None,
            message="Jaaql has not yet performed it's installation operation",
            column_name=None,
            _set=None,
            index=None,
            descriptor=descriptor
        )


class InvalidSecurityEventLock(JaaqlInterpretableHandledError):
    def __init__(self, descriptor=None):
        super().__init__(
            error_code=1013,
            http_response_code=422,
            table_name="security_event",
            message="Either security event does not exist, has already been used, has expired",
            column_name="event_lock",
            _set=None,
            index=None,
            descriptor=descriptor
        )


class MissingParameterInQuery(JaaqlInterpretableHandledError):
    def __init__(self, message, _set, descriptor=None):
        super().__init__(
            error_code=1014,
            http_response_code=422,
            table_name=None,
            message=message,
            column_name=None,
            _set=_set,
            index=None,
            descriptor=descriptor
        )


class ExpectedParameterInQuery(JaaqlInterpretableHandledError):
    def __init__(self, message, descriptor=None):
        super().__init__(
            error_code=1015,
            http_response_code=422,
            table_name=None,
            message=message,
            column_name=None,
            _set=None,
            index=None,
            descriptor=descriptor
        )


class TooManyUnlockAttempts(JaaqlInterpretableHandledError):
    def __init__(self, descriptor=None):
        super().__init__(
            error_code=1016,
            http_response_code=422,
            table_name="security_event",
            message="Too many attempts have been made to unlock this security event",
            column_name="unlock_code",
            _set=None,
            index=None,
            descriptor=descriptor
        )


class TooManyPasswordResetRequests(JaaqlInterpretableHandledError):
    def __init__(self, descriptor=None):
        super().__init__(
            error_code=1017,
            http_response_code=422,
            table_name="email_template",
            message="You have made too many requests to change your password in the past 24 hours. Please wait.",
            column_name="type",
            _set=None,
            index=None,
            descriptor=descriptor
        )


class DocumentStillRendering(JaaqlInterpretableHandledError):
    # A document asked for before its render has finished: 425, as the document routes answer it (a 425 raised with a message alone)
    def __init__(self, descriptor=None, message="The document has not finished rendering yet, please wait before requesting again."):
        super().__init__(
            error_code=1018,
            http_response_code=425,
            table_name="document_request",
            message=message,
            column_name="render_timestamp",
            _set=None,
            index=None,
            descriptor=descriptor
        )


class SecurityEventShortCodeExpired(JaaqlInterpretableHandledError):
    def __init__(self, descriptor=None):
        super().__init__(
            error_code=1019,
            http_response_code=422,
            table_name="security_event",
            message="The short unlock code has expired. Please use the long link found in your email.",
            column_name="unlock_code",
            _set=None,
            index=None,
            descriptor=descriptor
        )


class SecurityEventIncorrectShortUnlockCode(JaaqlInterpretableHandledError):
    def __init__(self, descriptor=None):
        super().__init__(
            error_code=1020,
            http_response_code=422,
            table_name="security_event",
            message="Incorrect unlock code. Please try again.",
            column_name="unlock_code",
            _set=None,
            index=None,
            descriptor=descriptor
        )


class UnsatisfactoryPasswordComplexity(JaaqlInterpretableHandledError):
    def __init__(self, descriptor=None):
        super().__init__(
            error_code=1021,
            http_response_code=422,
            table_name="account_password",
            message="The supplied password is not complex enough! It must contain either a number, a special character or an upper case character and not consist entirely of numbers. It must also be at least length 8.",
            column_name=None,
            _set=None,
            index=None,
            descriptor=descriptor
        )


class IncorrectPasswordVerification(JaaqlInterpretableHandledError):
    def __init__(self, descriptor=None):
        super().__init__(
            error_code=1022,
            http_response_code=422,
            table_name="account_password",
            message="Verification password incorrect.",
            column_name="hash",
            _set=None,
            index=None,
            descriptor=descriptor
        )


class UnhandledRemoteProcedureError(JaaqlInterpretableHandledError):
    def __init__(self, descriptor=None):
        super().__init__(
            error_code=1023,
            http_response_code=500,
            table_name=None,
            message="An unhandled exception has occurred with the remote procedure.",
            column_name=None,
            _set=None,
            index=None,
            descriptor=descriptor
        )


class CronExpressionError(JaaqlInterpretableHandledError):
    def __init__(self, message, descriptor=None):
        super().__init__(
            error_code=1024,
            http_response_code=422,
            table_name=None,
            message=message,
            column_name=None,
            _set=None,
            index=None,
            descriptor=descriptor
        )


class VerificationEmailRefused(JaaqlInterpretableHandledError):
    # Keycloak could not send the account's verification mail because the mail service refused the address, and the
    # Keycloak e-mail guard (jaaql/keycloak:26.8.3 and later) has put its baton-email-delivery required action on the
    # user, so the user's next Keycloak sign-in asks for another address
    def __init__(self, descriptor=None):
        super().__init__(
            error_code=1025,
            http_response_code=422,
            table_name=None,
            message="The mail service refused the verification email. Sign in again to enter a different address.",
            column_name=None,
            _set=None,
            index=None,
            descriptor=descriptor
        )


class VerificationEmailNotSent(JaaqlInterpretableHandledError):
    # Keycloak answered the request to send the account's verification mail with an error for any other reason: the mail
    # service down or refusing for another reason, the user disabled or without an address
    def __init__(self, descriptor=None):
        super().__init__(
            error_code=1026,
            http_response_code=502,
            table_name=None,
            message="The verification email could not be sent. Please try again in a moment.",
            column_name=None,
            _set=None,
            index=None,
            descriptor=descriptor
        )


class MalformedRequest(JaaqlInterpretableHandledError):
    # The request is not what its route takes: a body that is no JSON object, an argument missing or of another type, a query the application
    # does not have. The client's (400)
    def __init__(self, message, descriptor=None):
        super().__init__(
            error_code=1029,
            http_response_code=400,
            table_name=None,
            message=message,
            column_name=None,
            _set=None,
            index=None,
            descriptor=descriptor
        )


class ResourceNotFound(JaaqlInterpretableHandledError):
    # No route, or nothing the request names, is there. The client's (404)
    def __init__(self, message, descriptor=None):
        super().__init__(
            error_code=1030,
            http_response_code=404,
            table_name=None,
            message=message,
            column_name=None,
            _set=None,
            index=None,
            descriptor=descriptor
        )


class UnsupportedMethod(JaaqlInterpretableHandledError):
    # The route does not take the request's method; the answer's Allow names those it takes. The client's (405)
    def __init__(self, message, descriptor=None):
        super().__init__(
            error_code=1031,
            http_response_code=405,
            table_name=None,
            message=message,
            column_name=None,
            _set=None,
            index=None,
            descriptor=descriptor
        )


class RequestTooLarge(JaaqlInterpretableHandledError):
    # The request's body is over the request size limit (Flask's MAX_CONTENT_LENGTH). The client's (413)
    def __init__(self, message, descriptor=None):
        super().__init__(
            error_code=1032,
            http_response_code=413,
            table_name=None,
            message=message,
            column_name=None,
            _set=None,
            index=None,
            descriptor=descriptor
        )


class RequestRefused(JaaqlInterpretableHandledError):
    # Any other client error (4xx) JAAQL answers with a status and a message alone: 422 unless the route answers another (a database that
    # does not exist 460)
    def __init__(self, message, http_response_code=422, descriptor=None):
        super().__init__(
            error_code=1033,
            http_response_code=http_response_code,
            table_name=None,
            message=message,
            column_name=None,
            _set=None,
            index=None,
            descriptor=descriptor
        )



class IdentityServerUnreachable(JaaqlInterpretableHandledError):
    # The identity server (Keycloak) could not be asked what the request needs: down, hanging, too slow, failing verification, answering with
    # a server error, or already waited on by as many requests as a worker lets wait (jaaql/utilities/identity_provider.py). Not the client's:
    # 503, and reported as any server error is. cookie: a Set-Cookie value the answer carries (JAAQLModel.identity_server_unreachable_cookie)
    # The seconds a client is asked to wait before it tries again (Retry-After): a call that found it down or hanging is retried by the next
    # request at the earliest, and those wait at most SECONDS__wait_for_a_place for a place
    RETRY_AFTER = 10

    def __init__(self, descriptor=None, cookie: str = None):
        self.cookie = cookie
        self.retry_after = IdentityServerUnreachable.RETRY_AFTER
        super().__init__(
            error_code=1034,
            http_response_code=503,
            table_name=None,
            message="The identity server cannot be reached at the moment. Please try again in a moment.",
            column_name=None,
            _set=None,
            index=None,
            descriptor=descriptor
        )

class IdentityRealmUnknown(JaaqlInterpretableHandledError):
    # The identity server answered, but has no realm of the name the application's user registry gives (its discovery document answered 404),
    # or the registry's address is wrong: signing in is not possible until that is put right, and trying again does not help. A fault of the
    # box's configuration: 500, and reported as any server error is. realm: the realm's name, address: the discovery address as a log shows it
    def __init__(self, realm: str = None, address: str = None, descriptor=None):
        self.realm = realm
        super().__init__(
            error_code=1035,
            http_response_code=500,
            table_name=None,
            message=(ERR__identity_realm_unknown % realm) if realm else (ERR__identity_discovery_missing % address),
            column_name=None,
            _set=None,
            index=None,
            descriptor=descriptor
        )


class EmailNotDelivered(JaaqlInterpretableHandledError):
    # POST /email with await_delivery: the dispatcher could not hand the message to the mail server (an SMTP refusal, a login refused, a
    # certificate the service does not accept, a mail server that cannot be reached, an attachment that failed). reason: as mail_service.log
    # shows it, without a recipient's address. The message is not sent later
    def __init__(self, reason: str, descriptor=None):
        super().__init__(
            error_code=1036,
            http_response_code=502,
            table_name=None,
            message="The e-mail was not delivered: " + (reason or "the email service gave no reason"),
            column_name=None,
            _set=None,
            index=None,
            descriptor=descriptor
        )


class EmailStillQueued(JaaqlInterpretableHandledError):
    # POST /email with await_delivery: the message was still queued when the wait ended (SECONDS__await_delivery). It may yet be sent
    def __init__(self, seconds: int, descriptor=None):
        super().__init__(
            error_code=1037,
            http_response_code=504,
            table_name=None,
            message="The e-mail was not delivered within %d seconds: it is still queued and may yet be sent" % seconds,
            column_name=None,
            _set=None,
            index=None,
            descriptor=descriptor
        )


class EmailMayHaveBeenSent(JaaqlInterpretableHandledError):
    # POST /email with await_delivery: the connection to the mail server was lost once the message's DATA had begun, so the mail server may have
    # taken it (EmailManagerService.may_have_been_taken). It is not sent again, and its sender should not send it again either. reason: as
    # mail_service.log shows it, without a recipient's address
    def __init__(self, reason: str, descriptor=None):
        super().__init__(
            error_code=1037,
            http_response_code=504,
            table_name=None,
            message="The e-mail may have been sent: the mail server may have taken it before the connection to it was lost (" +
                    (reason or "the email service gave no reason") + "). It is not sent again",
            column_name=None,
            _set=None,
            index=None,
            descriptor=descriptor
        )


ERR__identity_realm_unknown = ("The identity server has no realm '%s', which this application signs in with, so signing in is not possible "
                               "until that realm exists or the application's identity provider names the right one. Trying again will not help.")
ERR__identity_discovery_missing = ("The identity server has no discovery document at %s, the address this application signs in with, so signing "
                                   "in is not possible until the address is put right. Trying again will not help.")


# The error a client error (4xx) is answered with when it was raised with a status and a message alone (an HttpStatusException, or werkzeug's
# own answer to a request it cannot route or read), by its status
CLIENT_ERRORS__by_status = {
    400: MalformedRequest,
    401: lambda message: UserUnauthorized(message=message),
    403: RequestForbidden,
    404: ResourceNotFound,
    405: UnsupportedMethod,
    409: RequestConflict,
    413: RequestTooLarge,
    425: lambda message: DocumentStillRendering(message=message)
}


def client_error(status: int, message: str) -> JaaqlInterpretableHandledError:
    """
    The JAAQL error, with its error code, that a client error (4xx) answers with, of the status and the message it was raised with, so that its
    body is JAAQL's usual one (error_code, message, table_name, index, column_name, set, descriptor) whoever raised it
    """
    make = CLIENT_ERRORS__by_status.get(status)
    return make(message) if make is not None else RequestRefused(message, status)
