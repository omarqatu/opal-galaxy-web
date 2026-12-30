#!/usr/bin/env python
import os, sys
if __name__ == "__main__":
    # The test command gets its own settings module (fast password hashing, see opal/test_settings.py).
    # Everything else, and anything that names DJANGO_SETTINGS_MODULE or --settings itself, is unchanged.
    testing = sys.argv[1:2] == ["test"]
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "opal.test_settings" if testing else "opal.settings")
    from django.core.management import execute_from_command_line
    execute_from_command_line(sys.argv)
