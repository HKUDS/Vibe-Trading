"""Run with the packaged interpreter in a fresh process, without networking."""

import sys
from importlib import import_module
from importlib.metadata import entry_points
from io import BytesIO
from pathlib import Path
from zipimport import zipimporter
from zoneinfo import ZoneInfo, reset_tzpath

import ccxt
import exchange_calendars as xcals
import openai
import openpyxl
from openai.resources.chat import Chat
from openai.types.responses import Response
import matplotlib
import numpy as np
import pandas as pd
import xlsxwriter
from scipy.stats import norm
from sklearn.linear_model import LinearRegression

assert (Path(sys.base_prefix) / "no-pydantic-plugins").is_file() == (not entry_points(group="pydantic"))

for name in ("ccxt", "openai", "authlib.integrations.httpx_client", "openpyxl", "dns.resolver",
             "mcp.server", "prompt_toolkit", "exchange_calendars", "pypdf", "xlsxwriter",
             "tzdata", "key_value", "langsmith"):
    sdk = import_module(name)
    if not isinstance(sdk.__loader__, zipimporter):
        raise RuntimeError(f"SDK not loaded from archive: {sdk.__name__}")
assert ccxt.binance().id == "binance"
assert openai.OpenAI and Chat and Response and matplotlib.get_data_path()
assert norm.cdf(0) == 0.5
x = pd.DataFrame({"x": np.arange(3)})
assert np.isclose(LinearRegression().fit(x, x.x).coef_[0], 1)

# Force the packaged time-zone database, even on Macs with system zoneinfo.
reset_tzpath(())
assert ZoneInfo.no_cache("Asia/Hong_Kong").key == "Asia/Hong_Kong"

assert xcals.get_calendar("XNYS").is_session("2025-01-02")
stream = BytesIO()
with xlsxwriter.Workbook(stream, {"in_memory": True}) as book:
    book.add_worksheet().write(0, 0, "desktop")
stream.seek(0)
assert openpyxl.load_workbook(stream).active["A1"].value == "desktop"
