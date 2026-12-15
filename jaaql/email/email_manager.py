import re

from typing import Callable
from jaaql.email.email_manager_service import Email, ERR__email_service_key, SECONDS__await_delivery
from http import HTTPStatus
from monitor.main import HEADER__security_bypass
import requests
from jaaql.exceptions.http_status_exception import HttpStatusException
from jaaql.constants import *
from urllib.parse import quote
from jaaql.utilities.utils_no_project_imports import load_template
from jaaql.utilities.utils import internal_service_url
from typing import Optional
from jaaql.mvc.handmade_queries import *

REGEX__html_entities = r'<.*?>'
REGEX__object_name = r'^[0-9a-zA-Z_]{1,63}$'

ERR__invalid_object_name = "Object name '%s' is invalid. Must match regex: " + REGEX__object_name

REGEX__email_parameter = r'({{)([a-zA-Z0-9_\-]+)(}})'
REGEX__email_uri_encoded_parameter = r'(\[\[)([a-zA-Z0-9_\-]+)(\]\])'
REPLACE__str = "{{%s}}"
REPLACE__uri_encoded_str = "[[%s]]"
ERR__missing_parameter = "Missing replacement parameter '%s' found in template but not in replacement variables. Available variables are: %s"
ERR__unexpected_parameter_in_template = "Unexpected parameter in template '%s'"

EMAIL_HTML__start = "<!DOCTYPE html PUBLIC \"-//W3C//DTD XHTML 1.0 Transitional//EN\" \"http://www.w3.org/TR/xhtml1/DTD/xhtml1-transitional.dtd\">\r\n<html xmlns=\"http://www.w3.org/1999/xhtml\" lang=\"en\">\r\n<body>\r\n"
EMAIL_HTML__end = "\r\n</body>\r\n</html>"

SUBJECT_MARKER = "Subject: "

ERR__email_service_refused = "The email service did not take the message: it answered %d"
ERR__unexpected_parameters = "Email parameters were not expected"
ERR__expected_parameters = "Email parameters were expected"


class EmailManager:

    def __init__(self, is_container: bool, service_key: str = None):
        self.is_container = is_container
        # The box's super bypass key, which the email service asks for (jaaql/email/email_manager_service.py, create_app)
        self.service_key = service_key

    def _send_email(self, email: Email, await_delivery: bool = False) -> Optional[dict]:
        """
        Hands the message to the email service, which sends it from its dispatcher's queue. With await_delivery, waits for the outcome and
        returns it (state delivered, failed with its reason, or queued when it is still waiting after SECONDS__await_delivery); else None as
        soon as the service has the message
        """
        url = internal_service_url(PORT__ems) + ENDPOINT__send_email
        headers = {HEADER__security_bypass: self.service_key or ""}
        if await_delivery:
            res = requests.post(url, json={**email.repr_json(), KEY__await_delivery: True}, headers=headers, timeout=SECONDS__await_delivery + 30)
        else:
            res = requests.post(url, json=email.repr_json(), headers=headers)
        if res.status_code == HTTPStatus.UNAUTHORIZED:
            # Never silent: the message was not sent
            raise Exception(ERR__email_service_key + ", and refused the key this process holds")
        if res.status_code >= 400:
            # Neither: the service did not queue it (a dispatcher it does not know), which a caller was told was sent until 5.3.41
            raise Exception(ERR__email_service_refused % res.status_code)
        return res.json() if await_delivery else None

    @staticmethod
    def uri_encode_replace(val):
        return quote(str(val))

    @staticmethod
    def replace_html_tags(val):
        return re.sub(REGEX__html_entities, "", val)

    @staticmethod
    def replace_tags_then_encode(val):
        return EmailManager.uri_encode_replace(EmailManager.replace_html_tags(val))

    def construct_and_send_email(self, application_templates_source: Optional[str], dispatcher: str, template: dict, to_email: str,
                                 parameters: Optional[dict], attachments=None, attachment_access_token: str = None,
                                 attachment_base_url: str = "", await_delivery: bool = False) -> Optional[dict]:
        loaded_template = load_template(self.is_container, application_templates_source, template[KG__email_template__content_url])

        loaded_template = self.perform_replacements(loaded_template, REPLACE__str, EmailManager.replace_html_tags, REGEX__email_parameter, parameters)
        loaded_template = self.perform_replacements(loaded_template, REPLACE__uri_encoded_str, EmailManager.replace_tags_then_encode,
                                                    REGEX__email_uri_encoded_parameter, parameters)

        first_line = loaded_template.split("\n")[0].strip()
        if SUBJECT_MARKER not in first_line:
            raise HttpStatusException("Email template does not have a subject on the first line denoted by 'Subject: '")
        subject = first_line.split(SUBJECT_MARKER)[1].strip()
        body = "\n".join(loaded_template.split("\n")[1:]).strip()

        if template[KG__email_template__content_url].lower().endswith(".template"):
            body = EMAIL_HTML__start + body + EMAIL_HTML__end

        if attachments is not None:
            attachment_list = attachments
            if not isinstance(attachment_list, list):
                attachment_list = [attachment_list]
            for attachment in attachment_list:
                attachment.format_attachment_url(attachment_base_url, self.is_container)

        return self._send_email(Email(template[KEY__application], template[KG__email_template__name], dispatcher, to_email, subject, body,
                                      attachments=attachments, attachment_access_token=attachment_access_token), await_delivery)

    def perform_replacements(self, html_template: str, replace_str: str, replace_func: Callable, replace_regex: str, args: dict = None):
        if args is None:
            args = {}

        for key, val in args.items():
            replace_val = str(val)
            html_template = html_template.replace(replace_str % key.upper(), replace_func(replace_val))

        matched = re.findall(replace_regex, html_template)
        if len(matched) != 0:
            raise HttpStatusException(ERR__missing_parameter % (matched[0][1], str(list(args.keys()))))

        return html_template
