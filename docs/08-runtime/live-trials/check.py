"""Offline smoke test of the six trial bundles, including cap across restarts."""
import subprocess
import sys
from prepare import LIMITS, prepare

probe = """
import sys,os
sys.path.insert(0,os.getcwd())
import trial
import main
from types import SimpleNamespace as NS
from unittest.mock import patch
def fake(**kw):
    return NS(model='fake',usage=NS(total_tokens=7),choices=[NS(finish_reason='stop')])
sys.argv=['trial.py','--check']
trial.run()
with patch.object(trial,'OpenAI',lambda **kw:NS(chat=NS(completions=NS(create=fake)))):
    call = trial.client().chat.completions.create
    if sys.argv and os.getenv("TRIAL_SECOND"):
        try: call()
        except SystemExit as e: assert 'cap' in str(e)
        else: raise AssertionError('cap bypassed')
    else: call()
a=trial.guarded_agent(llm_client=NS(),tool_registry=main.create_default_registry())
assert a.tools.dispatch("read_file",dict(path="../trial.json")).startswith("[trial denied]")
assert a.tools.dispatch("terminal",dict(command="not permitted")).startswith("[trial denied]")
assert a.tools.dispatch("web_search",{}).startswith("[trial denied]")
assert a.session_store.db_path == str(trial.ROOT/'session.db')
"""
if __name__ == "__main__":
    import os
    import tempfile
    for suite in LIMITS:
        with tempfile.TemporaryDirectory() as temp:
            tempfile.tempdir = temp
            try:
                path = prepare(suite, 1)
            finally:
                tempfile.tempdir = None
            for second in ("", "yes"):
                subprocess.run([sys.executable, "-E", "-B", "-c", probe], cwd=path, check=True,
                               env=dict(os.environ, TRIAL_SECOND=second,DUMMY_NO_INTERRUPT_LISTENER="1"))
            print(suite, "OK")
