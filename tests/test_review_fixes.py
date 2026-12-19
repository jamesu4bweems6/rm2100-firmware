"""Isolated regressions: no router, network access, or writes outside temp dirs.

Run with Python 3 + Node.js + BusyBox ash (preferred) or dash / Git for Windows.
The JS shim tests the MAC page. Campus portal tests run in native ucode.
"""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
DEFAULTS = ROOT / "files/etc/uci-defaults"


def heredoc(source, marker):
    return re.search(r"<<'" + marker + r"'\n(.*?)\n" + marker, source, re.S)[1]


MAC = heredoc((DEFAULTS / "95-campus-mac-luci").read_text(encoding="utf-8"), "UCEOF")
GUARD = heredoc((DEFAULTS / "89-campus-fw4guard").read_text(encoding="utf-8"), "GUARDEOF")
ENV = dict(os.environ)
git_bin = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Git/usr/bin"
if os.name == "nt" and git_bin.exists():
    ENV["PATH"] = str(git_bin) + os.pathsep + ENV["PATH"]
busybox = shutil.which("busybox", path=ENV["PATH"])
shell = shutil.which("dash", path=ENV["PATH"])
SHELL = [busybox, "ash"] if busybox else [shell] if shell else None


def run_shell(code, syntax=False, timeout=20):
    if not SHELL:
        raise RuntimeError("Install BusyBox ash or dash (Git for Windows includes dash)")
    # A file avoids Windows command-line truncation and text-mode stdin's
    # CRLF conversion. Firmware scripts must be tested with LF endings.
    with tempfile.TemporaryDirectory(prefix="campus-shell-") as temp:
        script = Path(temp) / "run.sh"
        script.write_text(code, encoding="utf-8", newline="\n")
        return subprocess.run(SHELL + (["-n"] if syntax else []) + [script.as_posix()],
                              env=ENV, capture_output=True, encoding="utf-8", timeout=timeout)


# String-pattern replace() is global in ucode. Keep this distinction from JS.
SHIM = r"""
const fs = require('fs');
const opts = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const commands = [];
const readfile = p => (opts.files || {})[p] ?? null;
const cursor = () => ({get: (c, s, o) => (opts.config || {})[o] ?? ''});
const length = s => s.length;
const substr = (s, i, n) => String(s).substr(i, n);
const trim = s => String(s).trim();
const split = (s, p) => String(s).split(p);
const index = (s, p) => String(s).indexOf(p);
const int = (s, base = 10) => typeof s === 'number' ? Math.trunc(s) : parseInt(s, base);
const regexp = s => new RegExp(s);
const match = (s, r) => r.global ? Array.from(String(s).matchAll(r)) : String(s).match(r);
const push = (a, ...v) => a.push(...v);
const filter = (a, fn) => a.filter(fn);
const replace = (s, p, r) => typeof p === 'string'
    ? String(s).replaceAll(p, r) : String(s).replace(p, r);
const sprintf = (fmt, ...args) => {
    let i = 0;
    return fmt.replace(/%02x|%s/g, m => m === '%02x'
        ? Number(args[i++]).toString(16).padStart(2, '0') : String(args[i++]));
};
const popen = cmd => {
    commands.push(cmd);
    if (opts.popenFails) return null;
    let out = '';
    return {read: () => out, close: () => {}};
};
"""


def run_rpc(source, object_name, action, **options):
    code = re.sub(r"^import .*?;", "", source, flags=re.M)
    code = re.sub(r"^return \{", "module.exports = {", code, count=1, flags=re.M)
    code = re.sub(r"for \(let (\w+) in ", r"for (let \1 of ", code)
    driver = (f"\nconst result = module.exports.{object_name}.{action}.call({{}}, opts.args || {{}});"
              "\nconsole.log(JSON.stringify({result, commands}));")
    with tempfile.TemporaryDirectory(prefix="campus-rpc-") as temp:
        script = Path(temp) / "rpc.js"
        data = Path(temp) / "input.json"
        script.write_text(SHIM + code + driver, encoding="utf-8")
        data.write_text(json.dumps(options), encoding="utf-8")
        p = subprocess.run(["node", str(script), str(data)], capture_output=True,
                           encoding="utf-8", timeout=20)
        if p.returncode:
            raise AssertionError(p.stderr)
        return json.loads(p.stdout)


class ReviewFixes(unittest.TestCase):
    def assert_shell_ok(self, script):
        p = run_shell(script)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stderr, "")
        return p.stdout

    def test_shell_syntax(self):
        for path in DEFAULTS.iterdir():
            with self.subTest(file=path.name):
                p = run_shell(path.read_text(encoding="utf-8"), syntax=True)
                self.assertEqual(p.returncode, 0, p.stderr)
        for script in (GUARD, (ROOT / 'files/etc/init.d/campus-portal').read_text(encoding='utf-8')):
            p = run_shell(script, syntax=True)
            self.assertEqual(p.returncode, 0, p.stderr)

    def test_guard_boot_and_first_boot_quarantine(self):
        installer = (DEFAULTS / "89-campus-fw4guard").read_text(encoding="utf-8")
        self.assertIn("/etc/init.d/campus-fw4guard start", installer)
        for action in ("boot", "start"):
            for render_rc, nft_rc, empty in ((0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 1)):
                with self.subTest(action=action, render_rc=render_rc, nft_rc=nft_rc, empty=empty):
                    with tempfile.TemporaryDirectory(prefix="campus-guard-") as temp:
                        base = Path(temp).as_posix()
                        rules = Path(temp) / "nftables.d"
                        rules.mkdir()
                        (rules / "test.nft").write_text("test")
                        wifi = Path(temp) / "wifi-lanonly.nft"
                        wifi.write_text("table bridge wifi_lanonly {}\n")
                        guard = GUARD.replace("/etc/nftables.d", base + "/nftables.d").replace("/etc/wifi-lanonly.nft", base + "/wifi-lanonly.nft")
                        guard = guard.replace("/usr/libexec/campus-antidetect/ctl", base + "/absent-controller")
                        # rc.common's default start()/boot() dispatch; no USE_PROCD.
                        script = 'start() { :; }; boot() { start "$@"; };\n' + guard
                        script += f'''
fw4() {{ [ {empty} = 1 ] || echo ruleset; return {render_rc}; }}
nft() {{ cat >/dev/null; return {nft_rc}; }}
logger() {{ :; }}
{action}
'''
                        self.assert_shell_ok(script)
                        rejected = bool(render_rc or nft_rc or empty)
                        self.assertEqual((rules / "test.nft").exists(), not rejected)
                        self.assertEqual((Path(temp) / "nftables.d.disabled/test.nft").exists(), rejected)
                        # WiFi 仅内网的网桥规则经 firewall include 引入，校验失败时也要停用（文件保留、内容换成空规则）
                        self.assertTrue(wifi.exists())
                        self.assertEqual("table bridge" in wifi.read_text(), not rejected)
                        self.assertEqual((Path(temp) / "nftables.d.disabled/wifi-lanonly.nft").exists(), rejected)

    def test_mac_format_and_global_unicast_bits(self):
        for first in ("00", "01", "a1", "ff"):
            mac = run_rpc(MAC, "campusmac", "rotate", files={
                "/proc/sys/kernel/random/uuid": first + "b2c3d4-e5f6-4718-893a-4b5c6d7e8f90\n"
            })["result"]["mac"]
            self.assertRegex(mac, r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$")
            self.assertEqual(int(mac[:2], 16) & 3, 0)

if __name__ == "__main__":
    print("Shell under test:", SHELL, flush=True)
    unittest.main(verbosity=2)
