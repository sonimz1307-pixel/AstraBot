"""Offline test. Requires Node.js for the simulated DOM."""
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = """<!doctype html><body><h2 id="clientTitle">Клиент #12</h2>
<div id="clientTab-partner"><h3>Партнёрка клиента</h3>
<div id="partnerInfo">Партнёрский профиль: TEST123
Статус: active</div></div></body>"""


class AdminCandidate(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.source = Path(tmp.name) / "source.html"
        self.target = Path(tmp.name) / "candidate.html"
        self.source.write_text(HTML, encoding="utf-8")

    def build(self):
        return subprocess.run([sys.executable, str(ROOT / "scripts/build_partner_admin.py"),
                               str(self.source), str(self.target)], capture_output=True)

    def test_refuse_overwrite(self):
        self.target = self.source
        self.assertNotEqual(self.build().returncode, 0)
        self.assertEqual(self.source.read_text(encoding="utf-8"), HTML)

    def test_unknown_layout(self):
        self.source.write_text(HTML.replace("clientTitle", "other"), encoding="utf-8")
        self.assertNotEqual(self.build().returncode, 0)
        self.assertFalse(self.target.exists())

    def test_no_second_install(self):
        self.assertEqual(self.build().returncode, 0)
        self.source.write_bytes(self.target.read_bytes())
        self.target.unlink()
        self.assertNotEqual(self.build().returncode, 0)

    def test_switch(self):
        if not shutil.which("node"):
            self.skipTest("Node unavailable")
        self.assertEqual(self.build().returncode, 0)
        source = self.target.read_text(encoding="utf-8")
        script = source.split('<script id="partnerStatementLink">')[1].split('</script>')[0]
        harness = r"""
const assert = require('node:assert/strict');
const title = {textContent:'Клиент #12'};
const info = {textContent:'Партнёрский профиль: TEST123\nСтатус: active'};
let button, click;
const heading = {after(b){ button=b; }};
const panel = {querySelector:s=>({'#partnerInfo':info,'h3':heading})[s]};
const document = {
  querySelector:s=>({'#clientTitle':title,'#clientTab-partner':panel})[s],
  createElement:()=>({style:{},addEventListener:(name,fn)=>{if(name==='click')click=fn;}})
};
const calls = [];
const window = {open:(...args)=>calls.push(args)};
class MutationObserver {
  constructor(fn){this.fn=fn;}
  observe(node){node.refresh=this.fn;}
}
"""
        verify = r"""
click();
title.textContent = 'Клиент #984';
click(); // old button before the observer runs must not open another account
assert.equal(calls.length, 1);
title.refresh();
click();
assert.deepEqual(calls, ['12','984'].map(id=>[
  '/api/partner/admin/users/'+id+'/commission-report','_blank','noopener,noreferrer']));
info.textContent = 'Партнёрский профиль: нет';
info.refresh();
assert.equal(button.disabled,true);
click();
title.textContent = 'Клиент #99/other';
info.textContent = 'Партнёрский профиль: TEST';
info.refresh();
assert.equal(button.disabled,true);
click();
assert.equal(calls.length,2);
"""
        subprocess.run(["node", "-"], input=harness + script + verify, text=True, check=True)
