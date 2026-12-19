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
# Substitute UCI and network I/O. Control both clocks and delays for boundary tests.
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
let sent = 0, submissions = 0, portal_user = null;
let entry_reply = null, reply_status = 200;
let online_ok = false, online_checks = 0;
let pause_ms = 0, pause_tick = false;
let fake_now = null, fake_mono = 100, cross_cutoff = false;
function test_time() { return fake_now ?? time(); }
function clear_session() {}
function check_online() { online_checks++; return online_ok; }
function request(url) {
    sent++;
    if (cross_cutoff)
        fake_now++;
    if (url == 'http://3.3.3.3/' && entry_reply)
        return entry_reply;
    if (url == 'http://3.3.3.3/' && portal_user)
        return {status:302, location:'http://10.1.110.2/portalLogout.do?wlanuserip=1&wlanacname=ac&username=' + portal_user};
    if (url == 'http://3.3.3.3/')
        return {status:302, location:'http://10.1.110.2/portal.do?wlanuserip=1&wlanacname=ac'};
    if (index(url, 'PortalJsonAction') >= 0)
        return {status:200, body:'{"authByRas":false,"portalForm":{"wlanuserip":"1","wlanacname":"ac","mac":"a"},"serverForm":{"serverip":"2","portalVer":0},"portalconfig":{"id":1,"timestamp":2,"uuid":"3"}}'};
    if (index(url, 'quickauth') >= 0) {
        submissions++;
        return {status:reply_status, body:readfile('reply')};
    }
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
if (ARGV[0] == 'expiry') {
    writefile('reply', '{"code":0}');
    fake_now = 1800000000;
    online_ok = true;
    run('login');
    assert(submissions == 1 && state().state == 'online', 'initial login');
    // A reachable external host cannot confirm which account owns the session.
    portal_user = 'other';
    fake_now += 3600;
    fake_mono += 2699;
    run(null);
    assert(sent == 4 && online_checks == 1, 'wall clock jump must not expire a fresh session');
    fake_now -= 7200;
    fake_mono += 1801;
    run(null);
    assert(sent == 5 && submissions == 1 && state().state == 'other_account',
           'successful ping must not renew a portal confirmation');
    portal_user = 'student';
    run(null);
    assert(sent == 6 && state().state == 'online', 'session confirmed again');
    portal_user = null;
    fake_mono += 4500;
    run(null);
    assert(sent == 10 && submissions == 2 && state().state == 'online',
           'expired session requires a new login even when ping succeeds');
} else if (ARGV[0] == 'schedule') {
    writefile('reply', '{"code":0}');
    cfg.active_start = '08:00';
    cfg.active_end = '22:00';
    let end = timelocal({year:2026, mon:12, mday:21, hour:22, min:0});
    fake_now = end - 1;
    pause_tick = true;
    let delay = run(null);
    assert(sent == 3 && submissions == 0 && state().state == 'scheduled' && delay == 30,
           'form delay crossed active_end');
    run('login');
    assert(submissions == 1 && state().state == 'online', 'explicit login outside schedule');
    cfg.active_start = '20:00';
    cfg.active_end = '06:00';
    cfg.day_1 = '1';
    fake_now = end + 7200 - 1;
    run('apply');
    assert(submissions == 1 && state().state == 'scheduled', 'midnight crossed into an excluded weekday');
    // A response arriving at the cutoff must stop the next request, even before a pause.
    fake_now = end - 2;
    cfg.active_end = '22:00';
    cross_cutoff = true;
    let before = sent;
    run(null);
    assert(sent == before + 2 && state().state == 'scheduled', 'HTTP request crossed active_end');
} else if (ARGV[0] == 'retry') {
    cfg.interval = '3000';
    writefile('reply', '{}');
    let delay = run(null);
    assert(state().state == 'bad_reply' && retry == 3000 && delay >= 1950 && delay <= 3600,
           'first retry bounded after jitter');
    delay = run(null);
    assert(retry == 3600 && delay >= 2340 && delay <= 3600, 'doubled retry bounded after jitter');
    writefile('reply', '{"code":0}');
    run(null);
    assert(retry == 0 && state().state == 'online', 'success clears backoff');
} else if (ARGV[0] == 'transient') {
    entry_reply = {status:503, body:'系统维护中，请稍后再试'};
    tick();
    assert(state().state == 'maintenance' && !deadline() && !held && retry == 90,
           'maintenance must not persist a cooldown');
    entry_reply = null;
    writefile('reply', '{"code":1000001,"message":"系统繁忙"}');
    fake_mono = next;
    tick();
    assert(submissions == 1 && state().state == 'unreachable' && retry == 180 && next > fake_mono,
           'temporary error should back off');
    assert(!stat(HOLD) && !deadline(), 'temporary error must not pause automatic login');
    writefile('reply', '{"code":0}');
    fake_mono = next;
    tick();
    assert(submissions == 2 && state().state == 'online' && retry == 0, 'automatic recovery without manual login');
} else if (ARGV[0] == 'long_ban') {
    fake_now = 1800000000;
    reply_status = 403;
    writefile('reply', '{"message":"","msg":"5秒后自动返回，\\u7981\\u7528\\u8ba4\\u8bc148\\u5c0f\\u65f630分钟"}');
    tick();
    let end = fake_now + 48 * 3600 + 30 * 60 + 60;
    assert(state().state == 'cooldown' && deadline() == end && state().until == end, 'persist full HTTP 403 wait');
    reply_status = 200;
    writefile('reply', '{"code":0}');
    fake_now += 86461;
    fake_mono += 86461;
    tick();
    assert(sent == 4 && deadline() == end, 'no automatic request after 24 hours');
    fake_now = end - 1;
    writefile(JOB, 'login');
    tick();
    assert(sent == 4 && state().state == 'cooldown', 'manual login cannot shorten cooldown');
    fake_now = end;
    writefile(JOB, 'login');
    tick();
    assert(submissions == 2 && state().state == 'online' && !deadline(), 'resume exactly at expiry');
} else if (ARGV[0] == 'ban') {
    writefile('reply', '{"code":"-1","message":"禁用认证30分钟"}');
    tick();
    assert(sent == 4 && state().state == 'cooldown', 'ban not recognized');
    assert(deadline() >= time() + 1858, 'ban not persisted');
    writefile(JOB, 'login');
    tick();
    assert(sent == 4, 'manual login during cooldown');
} else if (ARGV[0] == 'ban_nonstandard') {
    unlink(DEADLINE);
    unlink(DIR + '/until');
    until = 0;
    writefile('reply', '{"code":"fail","message":"认证失败","msg":"发现您当前网络环境存在代理行为,禁用认证30分钟"}');
    tick();
    assert(sent == 4 && state().state == 'cooldown', 'non-numeric code ban must not fall through to bad_reply');
    assert(deadline() >= time() + 1858, 'non-standard ban not persisted');
    writefile(JOB, 'login');
    tick();
    assert(sent == 4, 'manual login blocked during non-standard cooldown');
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
    pause_ms = 0;
    run(null);
    assert(sent == 25 && state().state == 'online' && pause_ms >= 3000, 'school holiday override + human pause');
    // Steady-state fast path: when already online, automatic cycle uses check_online() with 0 HTTP calls to 3.3.3.3
    online_ok = true;
    online_checks = 0;
    let steady_delay = run(null);
    assert(online_checks == 1 && sent == 25 && state().state == 'online', 'steady-state avoids polling 3.3.3.3');
    assert(steady_delay >= 59 && steady_delay <= 121, 'jittered steady-state delay');
    // Manual check always talks to portal even while online
    run('check');
    assert(sent == 26 && state().state == 'offline', 'manual check bypasses steady-state fast path');
    // Re-establish online, then simulate disconnect (check_online false -> re-login)
    run('login');
    assert(sent == 30 && state().state == 'online', 're-login');
    online_ok = false;
    pause_ms = 0;
    run(null);
    assert(online_checks == 2 && sent == 34 && state().state == 'online' && pause_ms >= 3000, 'offline triggers full re-login');
    // Pause crossing night cutoff must abort before quickauth.do
    cfg.extra_holidays = '';
    fake_now = cutoff - 2;
    pause_tick = true;
    let before_abort = sent;
    run(null);
    pause_tick = false;
    assert(sent == before_abort + 3 && state().state == 'night_pause', 'pause crossing cutoff aborts before quickauth');
}
"""
RPC_TEST = r"""
import { writefile, unlink } from 'fs';
writefile('pid', '100');
writefile('cmdline', '/usr/bin/ucode\x00/usr/share/campus-portal/worker.uc');
writefile('config', '');
let api = loadfile('./rpc.uc')()['campus.portal'];
assert(api.status.call().running, 'worker detection');
writefile('status', sprintf('%J', {state:'cooldown', until:time()+3600}));
assert(api.status.call().state == 'cooldown', 'RPC active cooldown');
writefile('status', sprintf('%J', {state:'cooldown', until:time()-1}));
assert(api.status.call().state == 'expired', 'RPC expires stale cooldown without a worker tick');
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
    worker = worker.replace('localtime()', 'localtime(test_time())').replace('clock(true)[0]', 'fake_mono')
    worker = worker.replace("import { cursor } from 'uci';", FAKE_UCI)
    worker = worker.replace("import { clear_session, request, check_online } from './http.uc';", FAKE_HTTP)
    worker = worker.replace("function wait_ms(ms) {\n\tsleep(ms);\n}", """
function wait_ms(ms) {
    let before = int(pause_ms / 1000);
    pause_ms += ms;
    if (pause_tick && fake_now != null)
        fake_now += int(pause_ms / 1000) - before;
}
""")
    assert "sleep(ms);" not in worker
    (base / 'worker.uc').write_text(worker + WORKER_TEST, encoding='utf-8', newline='\n')
    # Exercise the actual curl configuration writer without opening a connection.
    http = (MODULE / 'http.uc').read_text(encoding='utf-8')
    http = http.replace("import { popen, readfile, unlink } from 'fs';", r"""
let captured = [];
function popen(cmd, mode) {
    return {
        write: function(input) {
            push(captured, input);
            assert(index(input, 'CampusPortal/') < 0, 'must not send script UA');
            assert(index(input, 'user-agent = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36"\n') >= 0,
                   'missing realistic desktop Chrome User-Agent');
            assert(index(input, 'header = "Accept-Language: zh-CN,zh;q=0.9"\n') >= 0,
                   'missing Accept-Language');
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
for (let item in [
    { path: '/', mode: 'nav', post: null },
    { path: '/portal.do', mode: 'nav', post: null },
    { path: '/css/app.css', mode: 'css', post: null },
    { path: '/js/app.js', mode: 'js', post: null },
    { path: '/PortalJsonAction.do', mode: 'xhr', post: null },
    { path: '/quickauth.do', mode: true, post: null },
    { path: '/quickauthdisconn.do', mode: 'xhr', post: 'test=1' }
]) {
    let response = request('http://example.invalid' + item.path, 'http://example.invalid/', item.mode, item.post);
    assert(response?.status == 200, 'transport failed for ' + item.path);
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
            for cmd in (['transport.uc'], ['worker.uc', 'expiry'], ['worker.uc', 'schedule'],
                        ['worker.uc', 'retry'], ['worker.uc', 'transient'], ['worker.uc', 'long_ban'],
                        ['worker.uc', 'ban'], ['worker.uc', 'ban_nonstandard'],
                        ['worker.uc', 'restart'], ['check.uc']):
                with self.subTest(command=cmd):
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
        ntp = (FILES / 'etc/uci-defaults/96-campus-ntp-server').read_text(encoding='utf-8')
        self.assertNotIn('time.apple.com', ntp)
        for file in [*MODULE.glob('*.uc'), RPC, FILES / 'etc/init.d/campus-portal',
                     FILES / 'etc/uci-defaults/96-campus-ntp-server']:
            self.assertNotIn(b'\r', file.read_bytes())


if __name__ == '__main__':
    if sys.argv[1:2] == ['--stage']:
        stage(Path(sys.argv[2]))
    else:
        unittest.main(verbosity=2)
