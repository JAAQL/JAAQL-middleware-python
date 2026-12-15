from jaaql.patch import monkey_patch

monkey_patch()

# Every line this service prints reaches its log (mail_service.log, migration_service.log) as it is printed, whole: Python's own
# stdout, a file here, held them until 8 KiB had built up or the process ended (jaaql/utilities/line_output.py)
from jaaql.utilities import line_output

line_output.install()

from jaaql.services.migrations_manager_service import bootup
import os
from jaaql.constants import ENVIRON__vault_key, ENVIRON__local_install

bootup(os.environ.get(ENVIRON__vault_key), True, os.environ.get(ENVIRON__local_install) == "TRUE")
