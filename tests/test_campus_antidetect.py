"""校园网反检测中心（campus-antidetect）回归测试。

python tests/test_campus_antidetect.py
用 BusyBox ash / dash 实跑 /usr/libexec/campus-antidetect/ctl，uci、nft、fw4、dnsmasq、
https-dns-proxy、campus-uaproxy 用桩函数/桩脚本模拟；
CI 另用 --render-strict 生成含 UA 重定向、流数上限与 STUN/IGMP 的完整规则集交给真实 nft -c 校验。
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

from test_lan_transfer import shell

ROOT = Path(__file__).resolve().parents[1]
CTL = ROOT / 'files/usr/libexec/campus-antidetect/ctl'
CFG = ROOT / 'files/etc/config/campus-antidetect'
DEFAULT_NFT = ROOT / 'files/etc/nftables.d/10-campus-antidetect.nft'
DEFAULT_DNSMASQ = ROOT / 'files/etc/dnsmasq.d/90-campus-antidetect.conf'
INIT_UA = ROOT / 'files/etc/init.d/campus-uaproxy'
INIT_AD = ROOT / 'files/etc/init.d/campus-antidetect'
HOTPLUG = ROOT / 'files/etc/hotplug.d/iface/60-campus-antidetect'
DEFAULTS = ROOT / 'files/etc/uci-defaults/87-campus-antidetect'
BANNER = ROOT / 'files/etc/uci-defaults/99-campus-fix-banner'
VIEW = ROOT / 'files/www/luci-static/resources/view/campus-antidetect-v1.js'
MENU = ROOT / 'files/usr/share/luci/menu.d/luci-app-campus-antidetect.json'
ACL = ROOT / 'files/usr/share/rpcd/acl.d/luci-app-campus-antidetect.json'
UCITRACK = ROOT / 'files/usr/share/ucitrack/campus-antidetect.json'

STUBS = r'''
uci_set_one() {
	k=${1%%=*}
	v=${1#*=}
	case "$v" in "'"*"'") v=${v#\'}; v=${v%\'} ;; esac
	awk -v k="$k" -v v="$v" 'BEGIN{found=0}
		index($0, k "=") == 1 { print k "=" v; found=1; next }
		{ print }
		END { if (!found) print k "=" v }' "$STATE/uci.db" > "$STATE/uci.db.tmp" && mv "$STATE/uci.db.tmp" "$STATE/uci.db"
}
uci_del_one() {
	k=$1
	case "$k" in
		*"[0]")
			pref=${k%\[0\]}
			grep -q "^$pref" "$STATE/uci.db" 2>/dev/null || return 1
			awk -v p="$pref" 'index($0, p) != 1' "$STATE/uci.db" > "$STATE/uci.db.tmp" && mv "$STATE/uci.db.tmp" "$STATE/uci.db"
			return 0
			;;
		*)
			awk -v k="$k" 'index($0, k "=") != 1' "$STATE/uci.db" > "$STATE/uci.db.tmp" && mv "$STATE/uci.db.tmp" "$STATE/uci.db"
			return 0
			;;
	esac
}
uci() {
	[ "$1" = "-q" ] && shift
	cmd=$1; shift
	case "$cmd" in
		get)
			val=$(awk -v k="$1" 'index($0, k "=") == 1 { sub(/^[^=]*=/, ""); print; found=1; exit } END { if (!found) exit 1 }' "$STATE/uci.db") || return 1
			printf '%s\n' "$val"
			;;
		show)
			awk -v p="$1" 'index($0, p ".") == 1 || index($0, p "=") == 1 {
				eq = index($0, "=")
				k = substr($0, 1, eq - 1)
				v = substr($0, eq + 1)
				if (index($0, p "=") == 1) print k "=" v
				else print k "='\''" v "'\''"
			}' "$STATE/uci.db"
			;;
		set)
			uci_set_one "$1"
			;;
		delete)
			uci_del_one "$1"
			;;
		add)
			idx=$(grep -c "^$1\.@$2\[" "$STATE/uci.db" 2>/dev/null || echo 0)
			uci_set_one "$1.@$2[$idx]=$2"
			;;
		commit)
			cp "$STATE/uci.db" "$STATE/uci.committed"
			;;
		revert)
			[ -f "$STATE/uci.committed" ] && cp "$STATE/uci.committed" "$STATE/uci.db"
			;;
		batch)
			while IFS= read -r line; do
				line=$(printf '%s' "$line" | sed 's/^[[:space:]]*//')
				[ -n "$line" ] || continue
				case "$line" in \#*) continue ;; esac
				op=${line%% *}
				rest=${line#* }
				case "$op" in
					set) uci_set_one "$rest" ;;
					delete) uci_del_one "$rest" ;;
					add)
						p=${rest%% *}; t=${rest#* }
						idx=$(grep -c "^$p\.@$t\[" "$STATE/uci.db" 2>/dev/null || echo 0)
						uci_set_one "$p.@$t[$idx]=$t"
						;;
					commit) cp "$STATE/uci.db" "$STATE/uci.committed" ;;
				esac
			done
			;;
	esac
}
nft() {
	echo "nft $*" >> "$STATE/calls"
	case "$1 $2" in
		"-c -f")
			cp "$3" "$STATE/last_checked.nft"
			if [ -f "$STATE/nft_fail_all" ]; then return 1; fi
			if [ -f "$STATE/nft_fail_flowcap" ] && grep -q 'ct count over' "$3"; then return 1; fi
			if [ -f "$STATE/nft_fail_tcpts" ] && grep -q 'reset tcp option timestamp' "$3"; then return 1; fi
			return 0
			;;
		"list table")
			[ -f "$STATE/nft_table_out" ] && cat "$STATE/nft_table_out"
			return 0
			;;
	esac
	return 0
}
fw4() {
	echo "fw4 $*" >> "$STATE/calls"
	return 0
}
dnsmasq() {
	echo "dnsmasq $*" >> "$STATE/calls"
	[ -f "$STATE/dnsmasq_fail" ] && return 1
	return 0
}
pidof() {
	case "$1" in
		campus-uaproxy) [ -f "$STATE/ua_running" ] ;;
		https-dns-proxy) [ -f "$STATE/doh_running" ] ;;
		*) return 1 ;;
	esac
}
logger() { echo "log $*" >> "$STATE/calls"; }
lock() { :; }
sleep() { :; }
'''


def parse_default_uci():
    db = {}
    section = None
    for raw in CFG.read_text(encoding='utf-8').splitlines():
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        m = re.match(r"config\s+(\S+)\s+'([^']+)'", line)
        if m:
            section = m.group(2)
            db[f'campus-antidetect.{section}'] = m.group(1)
            continue
        m = re.match(r"option\s+(\S+)\s+'([^']*)'", line)
        if m and section:
            db[f'campus-antidetect.{section}.{m.group(1)}'] = m.group(2)
    return db


class FakeRouter:
    def __init__(self, sh, temp):
        self.sh = sh
        self.dir = Path(temp)
        self.db_path = self.dir / 'uci.db'
        self._write_db(parse_default_uci())
        (self.dir / 'uci.committed').write_text(self.db_path.read_text(encoding='utf-8'), encoding='utf-8', newline='\n')
        self.nft = self.dir / '10-campus-antidetect.nft'
        self.dnsmasq_dir = self.dir / 'dnsmasq.d'
        self.dnsmasq_dir.mkdir()
        self.dnsmasq_conf = self.dnsmasq_dir / '90-campus-antidetect.conf'
        self.resolv = self.dir / 'resolv.conf.auto'
        self.resolv.write_text('nameserver 10.1.1.1\nnameserver 10.1.1.2\n', encoding='utf-8', newline='\n')
        self.leases = self.dir / 'dhcp.leases'
        self.portal = self.dir / 'portal.status'
        self.ua_stats = self.dir / 'uaproxy.json'
        self.warn = self.dir / 'warn'
        self.quarantine = self.dir / 'nftables.d.disabled'
        self.quarantine.mkdir()

        self.ua_bin = self.dir / 'campus-uaproxy'
        self.ua_bin.write_text('#!/bin/sh\nexit 0\n', encoding='utf-8', newline='\n')
        self.ua_bin.chmod(0o755)

        self.ua_init = self.dir / 'init-uaproxy'
        self.ua_init.write_text(
            '#!/bin/sh\n'
            'echo "ua-init $*" >> "$STATE/calls"\n'
            'case "$1" in\n'
            '  start|restart) [ -f "$STATE/ua_start_fail" ] || : > "$STATE/ua_running" ;;\n'
            '  stop) rm -f "$STATE/ua_running" ;;\n'
            '  running) [ -f "$STATE/ua_running" ] ;;\n'
            'esac\n',
            encoding='utf-8', newline='\n')
        self.ua_init.chmod(0o755)

        self.doh_init = self.dir / 'init-doh'
        self.doh_init.write_text(
            '#!/bin/sh\n'
            'echo "doh-init $*" >> "$STATE/calls"\n'
            'case "$1" in\n'
            '  start|restart) [ -f "$STATE/doh_start_fail" ] || : > "$STATE/doh_running" ;;\n'
            '  stop) rm -f "$STATE/doh_running" ;;\n'
            '  running) [ -f "$STATE/doh_running" ] ;;\n'
            'esac\n',
            encoding='utf-8', newline='\n')
        self.doh_init.chmod(0o755)

        self.dnsmasq_init = self.dir / 'init-dnsmasq'
        self.dnsmasq_init.write_text('#!/bin/sh\necho "dnsmasq-init $*" >> "$STATE/calls"\n',
                                     encoding='utf-8', newline='\n')
        self.dnsmasq_init.chmod(0o755)

    def _write_db(self, db):
        lines = [f'{k}={v}\n' for k, v in sorted(db.items())]
        self.db_path.write_text(''.join(lines), encoding='utf-8', newline='\n')

    def uci(self):
        out = {}
        for line in self.db_path.read_text(encoding='utf-8').splitlines():
            if '=' in line:
                k, v = line.split('=', 1)
                out[k] = v
        return out

    def set_uci(self, key, val):
        db = self.uci()
        db[key] = val
        self._write_db(db)
        (self.dir / 'uci.committed').write_text(self.db_path.read_text(encoding='utf-8'), encoding='utf-8', newline='\n')

    def calls(self):
        f = self.dir / 'calls'
        return f.read_text(encoding='utf-8').splitlines() if f.exists() else []

    def reset_calls(self):
        (self.dir / 'calls').unlink(missing_ok=True)

    def run(self, *args):
        body = CTL.read_text(encoding='utf-8').replace('#!/bin/sh\n', '', 1)
        script = self.dir / 'ctl.sh'
        script.write_text(STUBS + body, encoding='utf-8', newline='\n')
        path_val = os.environ.get('PATH', '')
        sh_dir = str(Path(self.sh[0]).parent)
        if os.name == 'nt' and sh_dir not in path_val.split(os.pathsep):
            path_val = sh_dir + os.pathsep + path_val
        env = dict(
            os.environ,
            PATH=path_val,
            PYTHON_BIN=Path(sys.executable).as_posix(),
            STATE=self.dir.as_posix(),
            CAMPUS_AD_NFT=self.nft.as_posix(),
            CAMPUS_AD_DNSMASQ_DIR=self.dnsmasq_dir.as_posix(),
            CAMPUS_AD_DNSMASQ_CONF=self.dnsmasq_conf.as_posix(),
            CAMPUS_AD_RESOLV_AUTO=self.resolv.as_posix(),
            CAMPUS_AD_UAPROXY_BIN=self.ua_bin.as_posix(),
            CAMPUS_AD_UAPROXY_INIT=self.ua_init.as_posix(),
            CAMPUS_AD_UAPROXY_STATS=self.ua_stats.as_posix(),
            CAMPUS_AD_DOH_INIT=self.doh_init.as_posix(),
            CAMPUS_AD_DNSMASQ_INIT=self.dnsmasq_init.as_posix(),
            CAMPUS_AD_WAIT_LOOPS='1',
            CAMPUS_AD_LEASES=self.leases.as_posix(),
            CAMPUS_AD_PORTAL_STATUS=self.portal.as_posix(),
            CAMPUS_AD_WARN=self.warn.as_posix(),
            CAMPUS_AD_QUARANTINE=self.quarantine.as_posix(),
            CAMPUS_AD_LOCK=(self.dir / 'lock').as_posix(),
        )
        return subprocess.run(self.sh + [script.as_posix(), *args], capture_output=True, env=env, timeout=30)


class AntidetectCtlTests(unittest.TestCase):
    def setUp(self):
        self.sh = shell()
        if not self.sh:
            self.skipTest('需要 busybox ash 或 dash')
        temp = tempfile.TemporaryDirectory(prefix='campus-antidetect-')
        self.addCleanup(temp.cleanup)
        self.r = FakeRouter(self.sh, temp.name)

    def test_default_nft_matches_prerendered_and_wan_scoped(self):
        res = self.r.run('render-nft', '--no-ua')
        self.assertEqual(res.returncode, 0, res.stderr.decode())
        text = res.stdout.decode('utf-8')
        self.assertEqual(text, DEFAULT_NFT.read_text(encoding='utf-8'),
                         '仓库预渲染的 10-campus-antidetect.nft 必须与默认配置输出完全一致')
        # WAN-only scoping: never touch lo or br-lan
        self.assertIn('oifname != "lo" oifname != "br-lan" ip ttl set 128', text)
        self.assertIn('oifname != "lo" oifname != "br-lan" ip frag-off & 0x3fff == 0 ip id set numgen inc mod 65536', text)
        self.assertIn('tcp flags & (syn | ack) == syn reset tcp option timestamp counter', text)
        self.assertIn('iifname "br-lan" oifname != "lo" oifname != "br-lan" meta nfproto ipv6 counter drop', text)
        self.assertIn('udp dport 443 counter reject', text)
        self.assertIn('set campus_doh_ips4', text)
        self.assertNotIn('campus_uaproxy_redirect', text, '未运行 uaproxy 时绝不能写入 80 重定向')

    def test_uaproxy_redirect_respects_wifi_lanonly_and_bypass_sets(self):
        res = self.r.run('render-nft', '--force-ua')
        self.assertEqual(res.returncode, 0, res.stderr.decode())
        text = res.stdout.decode('utf-8')
        self.assertIn('set campus_uaproxy_bypass4', text)
        self.assertIn('3.3.3.3', text)
        self.assertIn('10.0.0.0/8', text)
        self.assertIn('192.168.0.0/16', text)
        self.assertIn('meta mark & 0x40000000 == 0 ip daddr != @campus_uaproxy_bypass4 tcp dport { 80, 8080 } counter redirect to :10880', text)

    def test_apply_disables_offload_and_starts_services_and_upstream_doh(self):
        self.r.set_uci('firewall.@defaults[0].flow_offloading', '1')
        self.r.set_uci('firewall.@defaults[0].flow_offloading_hw', '1')
        self.r.set_uci('dhcp.lan.ra', 'server')
        res = self.r.run('apply')
        self.assertEqual(res.returncode, 0, res.stderr.decode())
        db = self.r.uci()
        self.assertEqual(db['firewall.@defaults[0].flow_offloading'], '0')
        self.assertEqual(db['firewall.@defaults[0].flow_offloading_hw'], '0')
        self.assertEqual(db['dhcp.lan.ra'], 'disabled')
        self.assertEqual(db['dhcp.lan.dhcpv6'], 'disabled')
        self.assertEqual(db['dhcp.@dnsmasq[0].noresolv'], '1')
        self.assertEqual(db['https-dns-proxy.config.force_dns'], '0')
        self.assertEqual(db['https-dns-proxy.config.dnsmasq_config_update'], '-')
        dns_text = self.r.dnsmasq_conf.read_text(encoding='utf-8')
        self.assertIn('address=/use-application-dns.net/', dns_text)
        self.assertIn('address=/mask.icloud.com/', dns_text)
        self.assertIn('server=127.0.0.1#5053', dns_text)
        self.assertIn('server=127.0.0.1#5054', dns_text)
        self.assertIn('server=/edu.cn/10.1.1.1', dns_text)
        self.assertIn('server=/edu.cn/10.1.1.2', dns_text)
        self.assertIn('campus_uaproxy_redirect', self.r.nft.read_text(encoding='utf-8'))

    def test_doh_and_uaproxy_fail_safe_fallbacks(self):
        # 模拟先前曾启用 DoH（noresolv=1），随后代理启动失败，必须主动回退 noresolv=0 防止断网
        self.r.set_uci('dhcp.@dnsmasq[0].noresolv', '1')
        (self.r.dir / 'doh_start_fail').write_text('')
        (self.r.dir / 'ua_start_fail').write_text('')
        res = self.r.run('apply')
        self.assertEqual(res.returncode, 0, res.stderr.decode())
        self.assertEqual(self.r.uci().get('dhcp.@dnsmasq[0].noresolv'), '0', 'DoH 启动失败时必须回退普通上游 DNS')
        self.assertNotIn('server=127.0.0.1#5053', self.r.dnsmasq_conf.read_text(encoding='utf-8'))
        self.assertNotIn('campus_uaproxy_redirect', self.r.nft.read_text(encoding='utf-8'),
                         'uaproxy 启动失败时绝不能重定向 80 端口')
        warn = self.r.warn.read_text(encoding='utf-8')
        self.assertIn('campus-uaproxy', warn)
        self.assertIn('https-dns-proxy', warn)

    def test_nft_kernel_rejection_gracefully_degrades_optional_chains(self):
        res = self.r.run('profile', 'strict')
        self.assertEqual(res.returncode, 0, res.stderr.decode())
        self.assertIn('campus_flowcap', self.r.nft.read_text(encoding='utf-8'))
        self.assertIn('campus_stun_block', self.r.nft.read_text(encoding='utf-8'))
        self.assertIn('ip protocol igmp counter drop', self.r.nft.read_text(encoding='utf-8'))

        # 模拟目标内核不支持 ct count 与 reset tcp option timestamp
        (self.r.dir / 'nft_fail_flowcap').write_text('')
        (self.r.dir / 'nft_fail_tcpts').write_text('')
        res = self.r.run('apply-nft')
        self.assertEqual(res.returncode, 0, res.stderr.decode())
        text = self.r.nft.read_text(encoding='utf-8')
        self.assertNotIn('campus_flowcap', text)
        self.assertNotIn('campus_tcpts_strip', text)
        self.assertIn('campus_ttl_postrouting', text)
        self.assertIn('campus_ipid_postrouting', text)

        # 全部校验失败时保留现有文件不覆盖
        before = text
        (self.r.dir / 'nft_fail_all').write_text('')
        res = self.r.run('apply-nft')
        self.assertEqual(res.returncode, 3)
        self.assertEqual(self.r.nft.read_text(encoding='utf-8'), before)

    def test_refresh_dns_bypass_updates_on_wan_dns_change(self):
        self.r.run('apply')
        self.r.reset_calls()
        self.r.resolv.write_text('nameserver 10.2.3.4\n', encoding='utf-8', newline='\n')
        res = self.r.run('refresh-dns-bypass')
        self.assertEqual(res.returncode, 0, res.stderr.decode())
        dns_text = self.r.dnsmasq_conf.read_text(encoding='utf-8')
        self.assertIn('server=/edu.cn/10.2.3.4', dns_text)
        self.assertNotIn('10.1.1.1', dns_text)
        self.assertTrue(any(c.startswith('dnsmasq-init ') for c in self.r.calls()))

    def test_configure_validation_and_modes(self):
        for bad in [('ttl_mode=99',), ('ipid_mode=bogus',), ('synrate_limit=9999',),
                    ('ua_ports=abc',), ('unknown_opt=1',), ('noequals',)]:
            with self.subTest(bad=bad):
                self.assertEqual(self.r.run('configure', *bad).returncode, 2)

        res = self.r.run('configure', 'ttl_mode=64', 'ipid_mode=zero',
                         'doh_bypass_domains=edu.cn,portal.example.org;bad/dom',
                         'ua_preset=custom', 'ua_custom=CustomUA/1.0\r\nInject: 1')
        self.assertEqual(res.returncode, 0, res.stderr.decode())
        nft_text = self.r.nft.read_text(encoding='utf-8')
        self.assertIn('ip ttl set 64', nft_text)
        self.assertIn('ip frag-off & 0x7fff == 0x4000 ip id set 0', nft_text)
        self.assertEqual(self.r.uci()['campus-antidetect.main.doh_bypass_domains'], 'edu.cn portal.example.org')
        ua = self.r.run('resolve-ua').stdout.decode('utf-8').strip()
        self.assertEqual(ua, 'CustomUA/1.0Inject: 1')

        # 总开关关闭时清空规则
        self.assertEqual(self.r.run('configure', 'enabled=0').returncode, 0)
        self.assertIn('已关闭', self.r.nft.read_text(encoding='utf-8'))

    def test_status_json_aggregates_counters_clients_and_uaproxy(self):
        self.r.run('apply')
        (self.r.dir / 'nft_table_out').write_text(
            'table inet fw4 {\n'
            '\tchain campus_ttl_postrouting {\n'
            '\t\toifname != "lo" oifname != "br-lan" ip ttl set 128 counter packets 120 bytes 9600\n'
            '\t\toifname != "lo" oifname != "br-lan" ip6 hoplimit set 128 counter packets 5 bytes 400\n'
            '\t}\n'
            '\tchain campus_tcpts_strip {\n'
            '\t\tcounter packets 33 bytes 1980\n'
            '\t}\n'
            '\tchain campus_uaproxy_redirect {\n'
            '\t\tcounter packets 19 bytes 1140\n'
            '\t}\n'
            '}\n', encoding='utf-8', newline='\n')
        self.r.leases.write_text(
            '1700000000 aa:bb:cc:dd:ee:01 192.168.1.101 iPhone 01:aa\n'
            '1700000000 aa:bb:cc:dd:ee:02 192.168.1.102 DESKTOP-WIN *\n',
            encoding='utf-8', newline='\n')
        self.r.ua_stats.write_text(json.dumps({
            'running': True, 'http_rewritten': 19, 'passthrough': 4, 'unique_uas': 2,
            'ua_families': {'Windows': 7, 'iOS': 12, 'Android': 0, 'macOS': 0, 'Linux': 0, 'Other': 0}
        }), encoding='utf-8')
        self.r.portal.write_text('{"state":"online"}\n', encoding='utf-8')

        res = self.r.run('status')
        self.assertEqual(res.returncode, 0, res.stderr.decode())
        data = json.loads(res.stdout.decode('utf-8'))
        self.assertIs(data['config']['enabled'], True)
        self.assertIs(data['runtime']['flow_offloading'], False)
        self.assertIs(data['runtime']['uaproxy_running'], True)
        self.assertIs(data['runtime']['doh_running'], True)
        self.assertEqual(data['counters']['ttl_postrouting'], {'loaded': True, 'packets': 125})
        self.assertEqual(data['counters']['tcpts_strip'], {'loaded': True, 'packets': 33})
        self.assertEqual(data['counters']['uaproxy_redirect'], {'loaded': True, 'packets': 19})
        self.assertEqual(data['counters']['stun_block'], {'loaded': False, 'packets': 0})
        self.assertEqual(len(data['clients']), 2)
        self.assertEqual(data['runtime']['uaproxy_stats']['http_rewritten'], 19)
        self.assertEqual(data['portal']['state'], 'online')


class FileAndWorkflowTests(unittest.TestCase):
    def test_shell_syntax(self):
        sh = shell()
        if not sh:
            self.skipTest('需要 busybox ash 或 dash')
        for path in [CTL, INIT_UA, INIT_AD, HOTPLUG, DEFAULTS, BANNER]:
            with self.subTest(file=path.name):
                res = subprocess.run(sh + ['-n', path.as_posix()], capture_output=True, encoding='utf-8')
                self.assertEqual(res.returncode, 0, f'{path.name}: {res.stderr}')

    def test_files_lf_utf8_and_luci_hygiene(self):
        paths = [CTL, CFG, DEFAULT_NFT, DEFAULT_DNSMASQ, INIT_UA, INIT_AD, HOTPLUG,
                 DEFAULTS, BANNER, VIEW, MENU, ACL, UCITRACK]
        for p in paths:
            raw = p.read_bytes()
            self.assertNotIn(b'\r\n', raw, f'{p.name} 不能包含 CRLF')
            raw.decode('utf-8')
        menu = json.loads(MENU.read_text(encoding='utf-8'))['admin/network/campus-antidetect']
        self.assertEqual(ROOT / f"files/www/luci-static/resources/view/{menu['action']['path']}.js", VIEW)
        acl = json.loads(ACL.read_text(encoding='utf-8'))['luci-app-campus-antidetect']
        self.assertIn('/usr/libexec/campus-antidetect/ctl status', acl['read']['file'])
        self.assertIn('/usr/libexec/campus-antidetect/ctl configure *', acl['write']['file'])
        check = 'new Function(require("fs").readFileSync(process.argv[1], "utf8"))'
        res = subprocess.run(['node', '-e', check, str(VIEW)], capture_output=True, encoding='utf-8')
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertNotIn('innerHTML', VIEW.read_text(encoding='utf-8'))

    def test_build_workflow_integrates_uaproxy_doh_and_checks(self):
        build = (ROOT / '.github/workflows/build.yml').read_text(encoding='utf-8')
        self.assertIn('go test -v ./...', build)
        self.assertIn('GOOS=linux GOARCH=mipsle GOMIPS=softfloat', build)
        self.assertIn('PKGS="$PKGS https-dns-proxy"', build)
        self.assertIn('python3 tests/test_campus_antidetect.py', build)
        self.assertIn('--render-strict', build)
        self.assertIn('www/luci-static/resources/view/campus-antidetect-v1.js', build)


def render_strict(target):
    """CI：渲染严格档 + UA 重定向全量规则集，交给真实 nft -c 校验。"""
    sh = shell()
    with tempfile.TemporaryDirectory(prefix='campus-ad-strict-') as temp:
        r = FakeRouter(sh, temp)
        res = r.run('profile', 'strict')
        assert res.returncode == 0, res.stderr.decode()
        out = r.run('render-nft', '--force-ua')
        assert out.returncode == 0, out.stderr.decode()
        Path(target).write_bytes(out.stdout)
        text = out.stdout.decode('utf-8')
        for marker in ('campus_tcpts_strip', 'campus_ipid_postrouting', 'campus_ipv6_block',
                       'campus_flowcap', 'campus_doh_block', 'campus_stun_block', 'campus_uaproxy_redirect'):
            assert marker in text, f'missing {marker}'


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--render-strict':
        render_strict(sys.argv[2])
    else:
        unittest.main(verbosity=2)
