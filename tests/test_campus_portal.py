"""Run the service and rpcd code against temp state. Never access the real portal."""
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
FILES = ROOT / 'files'
MODULE = FILES / 'usr/share/campus-portal'
RPC = FILES / 'usr/share/rpcd/ucode/campus-portal'
UCODE = os.environ.get('UCODE_BIN') or shutil.which('ucode')

# Keep actual fs operations, atomic rename, locking, JSON handling and scheduler.
# Only substitute the two interfaces unavailable on the CI host (UCI and campus HTTP).
FAKE_UCI = """
let cfg = {enabled:'1', username:'student', password:'fake', interval:'90', night_pause:'0'};
function cursor() {
    return {
        get_all: () => cfg,
        set: function(pkg, section, key, value) { cfg[key] = value; return true; },
        commit: () => true
    };
}
"""
FAKE_HTTP = r"""
let sent = 0;
let fake_now = null, cross_cutoff = false;
function test_time() { return fake_now ?? time(); }
function clear_session() {}
function request(url) {
    sent++;
    if (cross_cutoff)
        fake_now++;
    if (url == 'http://3.3.3.3/')
        return {status:302, location:'http://10.1.110.2/portal.do?wlanuserip=1&wlanacname=ac'};
    if (index(url, 'PortalJsonAction') >= 0)
        return {status:200, body:'{"authByRas":false,"portalForm":{"wlanuserip":"1","wlanacname":"ac","mac":"a"},"serverForm":{"serverip":"2","portalVer":0},"portalconfig":{"id":1,"timestamp":2,"uuid":"3"}}'};
    if (index(url, 'quickauth') >= 0)
        return {status:200, body:readfile('reply')};
    return {status:200};
}
"""
WORKER_TEST = r"""
import { writefile } from 'fs';
function state() { return json(readfile(DIR + '/status')); }
let busy = acquire();
tick();
assert(sent == 0, 'overlapping login');
busy.close();
if (ARGV[0] == 'ban') {
    writefile('reply', '{"code":"-1","message":"禁用认证30分钟"}');
    tick();
    assert(sent == 4 && state().state == 'cooldown', 'ban not recognized');
    assert(deadline() >= time() + 1858, 'ban not persisted');
    writefile(JOB, 'login');
    tick();
    assert(sent == 4, 'manual login during cooldown');
} else {
    tick();
    assert(sent == 0 && state().state == 'cooldown', 'restart during cooldown');
    until = time() - 1;
    writefile('reply', '{"code":-1,"message":"密码错误 fake"}');
    writefile(JOB, 'login');
    tick();
    assert(!stat(DEADLINE) && held && sent == 4, 'rejection handling');
    assert(index(readfile(DIR + '/status'), 'fake') < 0, 'leaked password');
    next = 0;
    tick();
    assert(sent == 4, 'automatic retry after rejection');
    writefile(JOB, 'logout');
    tick();
    assert(held && sent == 5 && state().state == 'offline', 'logout pause');
    writefile('reply', '{"code":"0"}');
    writefile(JOB, 'login');
    tick();
    assert(!held && state().state == 'online' && sent == 9, 'manual resume');
    cfg.enabled = '0';
    writefile(JOB, 'apply');
    tick();
    assert(sent == 9 && state().state == 'disabled', 'disabled auto-login');
    writefile(JOB, 'check');
    tick();
    assert(sent == 10 && state().state == 'offline', 'read-only check');
    cfg.enabled = '1';
    cfg.night_pause = '1';
    let cutoff = timelocal({year:2026, mon:12, mday:20, hour:23, min:30});
    fake_now = cutoff - 1;
    assert(run('apply') == 1 && sent == 14, 'interval crosses cutoff');
    fake_now = cutoff;
    retry = 3600;
    run(null);
    assert(sent == 14 && state().state == 'night_pause' && retry == 0, 'Sunday pause');
    fake_now = cutoff + 7 * 3600 - 1;
    assert(run(null) == 1 && sent == 14, 'resume deadline');
    fake_now++;
    run(null);
    assert(sent == 18 && state().state == 'online', 'Monday 06:30 reconnect');
    fake_now = cutoff - 2;
    cross_cutoff = true;
    run(null);
    assert(sent == 20 && state().state == 'night_pause', 'do not submit across cutoff');
    cross_cutoff = false;
    run('check');
    assert(sent == 21 && state().state == 'offline', 'explicit night check');
    cfg.extra_holidays = '2026-12-21';
    run(null);
    assert(sent == 25 && state().state == 'online', 'school holiday override');
}
"""
RPC_TEST = r"""
import { writefile, unlink } from 'fs';
writefile('pid', '100');
writefile('cmdline', '/usr/bin/ucode\x00/usr/share/campus-portal/worker.uc');
writefile('config', '');
let api = loadfile('./rpc.uc')()['campus.portal'];
assert(api.status.call().running, 'worker detection');
assert(!api.settings.call().password && api.settings.call().has_password, 'password disclosure');
let args = {username:'new',password:'',enabled:true,start:'',end:'',interval:90,days:'0123456'};
assert(api.save.call({args}).error, 'old password reused for another user');
args.password = 'new-secret';
args.interval = 1;
assert(api.save.call({args}).error, 'invalid interval');
args.interval = 60;
args.resume_time = '25:00';
assert(api.save.call({args}).error, 'invalid recovery');
args.resume_time = '06:30';
args.night_pause = true;
args.extra_holidays = '2027-02-30';
assert(api.save.call({args}).error, 'invalid holiday');
args.extra_holidays = '2027-03-03\n2027-03-05';
assert(api.save.call({args}).queued, 'valid settings rejected');
let settings = api.settings.call();
assert(settings.night_pause && settings.resume_time == '06:30' && settings.extra_holidays == '2027-03-03 2027-03-05',
       'school settings round trip');
assert(api.action.call({args:{action:'login'}}).error, 'overwrote queued command');
unlink('./job');
assert(api.action.call({args:{action:'invalid'}}).error, 'accepted unknown action');
writefile('until', '' + (time() + 1000));
assert(api.action.call({args:{action:'login'}}).error, 'RPC cooldown guard');
unlink('until');
assert(api.action.call({args:{action:'logout'}}).queued, 'manual logout');
"""


def stage(base):
    base.mkdir(exist_ok=True)
    shutil.copy(MODULE / 'portal.uc', base)
    control = (MODULE / 'control.uc').read_text(encoding='utf-8')
    control = control.replace('/var/run/campus-portal', '.').replace('/etc/campus-auth.banuntil', 'deadline')
    control = control.replace('/tmp/campus-auth.banuntil', 'fallback')
    (base / 'control.uc').write_text(control, encoding='utf-8', newline='\n')
    worker = (MODULE / 'worker.uc').read_text(encoding='utf-8').split('while (true) {')[0]
    worker = re.sub(r'\btime\(\)', 'test_time()', worker)
    worker = worker.replace("import { cursor } from 'uci';", FAKE_UCI)
    worker = worker.replace("import { clear_session, request } from './http.uc';", FAKE_HTTP)
    (base / 'worker.uc').write_text(worker + WORKER_TEST, encoding='utf-8', newline='\n')
    # Exercise the actual curl configuration writer without opening a connection.
    http = (MODULE / 'http.uc').read_text(encoding='utf-8')
    http = http.replace("import { popen, readfile, unlink } from 'fs';", r"""
function popen(cmd, mode) {
    return {
        write: function(input) {
            assert(index(input, 'user-agent = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) CampusPortal/1.0"\n') >= 0,
                   'missing desktop User-Agent');
            return length(input);
        },
        close: () => 0
    };
}
function readfile(path) { return 'HTTP/1.1 200 OK\r\n\r\n'; }
function unlink(path) {}
""")
    assert "import { popen" not in http
    (base / 'http.uc').write_text(http, encoding='utf-8', newline='\n')
    (base / 'transport.uc').write_text("""
import { request } from './http.uc';
for (let path in ['/', '/portal.do', '/PortalJsonAction.do', '/quickauth.do', '/quickauthdisconn.do']) {
    let response = request('http://example.invalid' + path, 'http://example.invalid/',
                           path != '/' && path != '/portal.do', path == '/quickauthdisconn.do' ? 'test=1' : null);
    assert(response?.status == 200, 'transport failed');
}
""", encoding='utf-8', newline='\n')
    rpc = RPC.read_text(encoding='utf-8').replace("import { cursor } from 'uci';", FAKE_UCI)
    rpc = rpc.replace('/usr/share/campus-portal/control.uc', './control.uc')
    rpc = rpc.replace('/var/run/campus-portal.pid', 'pid').replace("'/proc/' + pid + '/cmdline'", "'cmdline'")
    rpc = rpc.replace('/etc/config/campusauth', 'config')
    (base / 'rpc.uc').write_text(rpc, encoding='utf-8', newline='\n')
    (base / 'check.uc').write_text(RPC_TEST, encoding='utf-8', newline='\n')


class CampusPortal(unittest.TestCase):
    @unittest.skipUnless(UCODE, 'native ucode required')
    def test_worker_and_rpc(self):
        with tempfile.TemporaryDirectory() as tmp:
            stage(Path(tmp))
            for cmd in (['transport.uc'], ['worker.uc', 'ban'], ['worker.uc', 'restart'], ['check.uc']):
                subprocess.run([UCODE, *cmd], check=True, cwd=tmp, timeout=10)

    def test_overlay(self):
        self.assertFalse((FILES / 'etc/uci-defaults/93-campus-auth').exists())
        cfg = (FILES / 'etc/config/campusauth').read_text(encoding='utf-8')
        for key in ('username', 'password'):
            self.assertIn(f"option {key} ''", cfg)
        acl = json.loads((FILES / 'usr/share/rpcd/acl.d/luci-app-campus-portal.json').read_text())
        access = acl['luci-app-campus-portal']
        self.assertEqual(access['read'], {'ubus': {'campus.portal': ['status']}})
        self.assertIn('action', access['write']['ubus']['campus.portal'])
        network = (MODULE / 'http.uc').read_text(encoding='utf-8')
        self.assertIn("popen(CURL, 'w')", network)
        self.assertIn('--config -', network)
        self.assertNotIn('popen(', RPC.read_text(encoding='utf-8'))
        for file in [*MODULE.glob('*.uc'), RPC, FILES / 'etc/init.d/campus-portal']:
            self.assertNotIn(b'\r', file.read_bytes())


if __name__ == '__main__':
    if sys.argv[1:2] == ['--stage']:
        stage(Path(sys.argv[2]))
    else:
        unittest.main(verbosity=2)
