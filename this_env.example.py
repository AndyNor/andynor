# -*- coding: utf-8 -*-
import os
def this_env():
	os.environ["THIS_ENV"] = 'DEV' # "DO_PROD" | "DEV"

# Production uses secrets_prod.load_secrets() and THIS_ENV = 'DO_PROD'.
from secrets_dev import load_secrets
load_secrets()
