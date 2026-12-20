#!/bin/sh
# Which way this box goes to its identity server, shown and switched (jaaql/utilities/identity_mode.py)
exec /usr/local/bin/python3 -I -m jaaql.utilities.identity_mode "$@"
