from jaaql.patch import monkey_patch

monkey_patch()

# Every line this service prints reaches its log (mail_service.log, migration_service.log) as it is printed, whole: Python's own
# stdout, a file here, held them until 8 KiB had built up or the process ended (jaaql/utilities/line_output.py)
from jaaql.utilities import line_output

line_output.install()

from jaaql.email.email_manager_service import create_flask_app
import os
from jaaql.constants import ENVIRON__vault_key

create_flask_app(os.environ.get(ENVIRON__vault_key), True)
