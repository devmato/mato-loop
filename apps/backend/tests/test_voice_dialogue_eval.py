import runpy
from pathlib import Path
from types import SimpleNamespace


def test_spoken_values_require_more_than_an_audible_reply(monkeypatch):
    scripts = Path(__file__).resolve().parents[3] / 'scripts'
    monkeypatch.syspath_prepend(str(scripts))
    check = runpy.run_path(str(scripts / 'voice-dialogue.py'))['check']
    trial = dict(error=None, events=[], target='Sprachtest')
    replies = ['Ich habe keinen Termin genannt.', '3,5 Grad um 14:35 Uhr.', 'Minus 3,5 Grad um 14:35 Uhr.']
    assert [check('speech', SimpleNamespace(dispatches=[]), [dict(trial, heard=text)])
            for text in replies] == ['check-values', 'check-values', 'ok']
