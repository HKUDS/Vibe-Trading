"""Concurrent real PDF tool calls must neither abort nor mix document text."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


def test_parallel_pdf_calls_complete_in_an_isolated_process(tmp_path):
    pytest.importorskip("pypdfium2")
    canvas = pytest.importorskip("reportlab.pdfgen.canvas")
    paths=[]
    for label in ("Alpha", "Beta"):
        path=tmp_path/(label+".pdf")
        writer=canvas.Canvas(str(path))
        for number in range(4):
            writer.drawString(35,750,f"{label} original financial source page {number}: a sufficiently long native sentence.")
            writer.showPage()
        writer.save()
        paths.append(str(path))
    script="""
import json,sys
from concurrent.futures import ThreadPoolExecutor
from src.config.accessor import get_env_config
from src.tools.path_utils import FileRoots
from src.tools.doc_reader_tool import DocReaderTool
paths=json.loads(sys.argv[1]); tool=DocReaderTool(roots=FileRoots.from_config(get_env_config().api))
def read(n):
    r=json.loads(tool.execute(file_path=paths[n%2],pages='1-3'))
    expected='Alpha' if n%2==0 else 'Beta'
    other='Beta' if n%2==0 else 'Alpha'
    assert r['status']=='ok' and r['pages_read']==3 and expected in r['text'] and other not in r['text'],r
    return r['file']
with ThreadPoolExecutor(max_workers=4) as pool:
    values=list(pool.map(read,range(24)))
print(json.dumps(values))
"""
    env=dict(os.environ,VIBE_TRADING_HOME=str(tmp_path/"runtime"),
             VIBE_TRADING_ALLOWED_FILE_ROOTS=str(tmp_path),VIBE_TRADING_OCR_ENGINE="none")
    env["PYTHONPATH"]=str(Path(__file__).parents[1])+os.pathsep+env.get("PYTHONPATH","")
    result=subprocess.run([sys.executable,"-X","faulthandler","-c",script,json.dumps(paths)],
                          env=env,capture_output=True,text=True,timeout=25)
    assert result.returncode==0,result.stderr
    assert json.loads(result.stdout)==["Alpha.pdf","Beta.pdf"]*12
