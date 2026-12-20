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
VIEW = ROOT / 'files/www/luci-static/resources/view/campus-antidetect-v4.js'
MENU = ROOT / 'files/usr/share/luci/menu.d/luci-app-campus-antidetect.json'
ACL = ROOT / 'files/usr/share/rpcd/acl.d/luci-app-campus-antidetect.json'
UCITRACK = ROOT / 'files/usr/share/ucitrack/campus-antidetect.json'

STUBS = r'''
uci_set_one() {
	k=${1%%=*}
	v=${1#*=}
	if [ "$k" = https-dns-proxy.config.dnsmasq_config_update ] && [ -f "$STATE/doh_set_fail" ]; then
		return 1
	fi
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
			if [ "$1" = https-dns-proxy ] && [ -f "$STATE/doh_commit_fail" ]; then
				return 1
			fi
			if [ "$1" = dhcp ] && [ -f "$STATE/dhcp_commit_fail_once" ]; then
				rm -f "$STATE/dhcp_commit_fail_once"
				return 1
			fi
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
					set) uci_set_one "$rest" || return 1 ;;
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
	[ ! -f "$STATE/fw4_fail" ]
}
dnsmasq() {
	echo "dnsmasq $*" >> "$STATE/calls"
	[ -f "$STATE/dnsmasq_fail" ] && return 1
	return 0
}
pidof() {
	case "$1" in
		campus-uaproxy) [ -f "$STATE/ua_running" ] && echo 12345 ;;
		https-dns-proxy) [ -f "$STATE/doh_running" ] && echo "12401 12402" ;;
		*) return 1 ;;
	esac
}
netstat() {
	if [ "$1" = -lnup ]; then
		[ -f "$STATE/doh_running" ] || return 0
		listeners='5053 5054'
		[ ! -f "$STATE/listeners" ] || listeners=$(cat "$STATE/listeners")
		for port in $listeners; do
			pid=12401
			[ "$port" = 5054 ] && pid=12402
			[ ! -f "$STATE/wrong_doh_owner" ] || pid=124
			echo "udp 0 0 127.0.0.1:$port 0.0.0.0:* $pid/https-dns-proxy"
		done
		return 0
	fi
	[ -f "$STATE/ua_running" ] && [ ! -f "$STATE/no_listener" ] || return 0
	pid=12345
	[ ! -f "$STATE/wrong_listener" ] || pid=1234
	port=$(uci -q get campus-antidetect.main.ua_listen_port)
	echo "tcp 0 0 0.0.0.0:$port 0.0.0.0:* LISTEN $pid/campus-uaproxy"
}
logger() { echo "log $*" >> "$STATE/calls"; }
flock() {
	if [ "$USE_SYSTEM_FLOCK" = 1 ]; then
		command flock "$@"
		return $?
	fi
	if [ "$TEST_LOCKED" = 1 ]; then
		echo "recursive lock $*" >> "$STATE/calls"
		return 1
	fi
	echo "flock $*" >> "$STATE/calls"
	[ ! -f "$STATE/lock_busy" ] || return 1
	export TEST_LOCKED=1
}
sleep() { :; }
if [ -f "$STATE/watch-times" ]; then
	exec 8< "$STATE/watch-times"
	sleep() {
		[ "$1" = 15 ] || return 0
		read -r up wall <&8 || return 1
		echo "$up 0.00" > "$STATE/uptime"
		echo "tick $up" >> "$STATE/calls"
	}
	date() { echo "$wall"; }
fi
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
        self.runtime = self.dir / 'run'
        self.quarantine = self.dir / 'nftables.d.disabled'
        self.quarantine.mkdir()

        self.ua_bin = self.dir / 'campus-uaproxy'
        self.ua_bin.write_text(
            '#!/bin/sh\n'
            '[ "$1" = -check-dns ] || exit 1\n'
            'echo "probe $2" >> "$STATE/calls"\n'
            '[ ! -f "$STATE/probe_fail" ] || exit 1\n'
            'if [ -f "$STATE/healthy" ]; then cat "$STATE/healthy"; else echo "$2" | tr , " "; fi\n',
            encoding='utf-8', newline='\n')
        self.ua_bin.chmod(0o755)

        self.ua_init = self.dir / 'init-uaproxy'
        # rc.common calls stop (and the actual service_stopped hook) on restart too.
        hook = re.search(r'(?ms)^service_stopped\(\) \{.*?^\}', INIT_UA.read_text(encoding='utf-8'))[0]
        self.ua_init.write_text(
            '#!/bin/sh\n'
            'CTL="$STATE/ctl.sh"\n' + hook + '\n'
            'echo "ua-init $*" >> "$STATE/calls"\n'
            'case "$1" in stop|restart) rm -f "$STATE/ua_running"; service_stopped ;; esac\n'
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
            '[ ! -f "$STATE/doh_${1}_fail" ] || exit 1\n'
            'case "$1" in\n'
            '  start|restart) [ -f "$STATE/doh_start_fail" ] || : > "$STATE/doh_running" ;;\n'
            '  stop) rm -f "$STATE/doh_running" ;;\n'
            '  running) [ -f "$STATE/doh_running" ] ;;\n'
            'esac\n',
            encoding='utf-8', newline='\n')
        self.doh_init.chmod(0o755)

        self.dnsmasq_init = self.dir / 'init-dnsmasq'
        self.dnsmasq_init.write_text(
            '#!/bin/sh\necho "dnsmasq-init $*" >> "$STATE/calls"\n'
            'if [ "$1" = restart ]; then\n'
            '  if [ -f "$STATE/restart_fail_once" ]; then rm -f "$STATE/restart_fail_once"; exit 1; fi\n'
            '  if [ -f "$CAMPUS_AD_DNSMASQ_CONF" ]; then cp "$CAMPUS_AD_DNSMASQ_CONF" "$STATE/live.conf"; fi\n'
            'fi\n', encoding='utf-8', newline='\n')
        self.dnsmasq_init.chmod(0o755)
        self.firewall_init = self.dir / 'init-firewall'
        self.firewall_init.write_text(
            '#!/bin/sh\necho "firewall-init $*" >> "$STATE/calls"\n'
            '[ ! -f "$STATE/firewall_fail" ]\n', encoding='utf-8', newline='\n')
        self.firewall_init.chmod(0o755)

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

    def run(self, *args, real_lock=False):
        body = CTL.read_text(encoding='utf-8').replace('#!/bin/sh\n', '', 1)
        script = self.dir / 'ctl.sh'
        script.write_text('#!/bin/sh\n' + STUBS + body, encoding='utf-8', newline='\n')
        script.chmod(0o755)
        path_val = os.environ.get('PATH', '')
        sh_dir = str(Path(self.sh[0]).parent)
        if os.name == 'nt' and sh_dir not in path_val.split(os.pathsep):
            path_val = sh_dir + os.pathsep + path_val
        env = dict(
            os.environ,
            PATH=path_val,
            PYTHON_BIN=Path(sys.executable).as_posix(),
            STATE=self.dir.as_posix(),
            USE_SYSTEM_FLOCK='1' if real_lock else '0',
            CAMPUS_AD_NFT=self.nft.as_posix(),
            CAMPUS_AD_DNSMASQ_DIR=self.dnsmasq_dir.as_posix(),
            CAMPUS_AD_DNSMASQ_CONF=self.dnsmasq_conf.as_posix(),
            CAMPUS_AD_RESOLV_AUTO=self.resolv.as_posix(),
            CAMPUS_AD_UAPROXY_BIN=self.ua_bin.as_posix(),
            CAMPUS_AD_UAPROXY_INIT=self.ua_init.as_posix(),
            CAMPUS_AD_UAPROXY_STATS=self.ua_stats.as_posix(),
            CAMPUS_AD_DOH_INIT=self.doh_init.as_posix(),
            CAMPUS_AD_DNSMASQ_INIT=self.dnsmasq_init.as_posix(),
            CAMPUS_AD_FIREWALL_INIT=self.firewall_init.as_posix(),
            CAMPUS_AD_RUN_DIR=self.runtime.as_posix(),
            CAMPUS_AD_UPTIME=(self.dir / 'uptime').as_posix(),
            CAMPUS_AD_WAIT_LOOPS='1',
            CAMPUS_AD_LEASES=self.leases.as_posix(),
            CAMPUS_AD_PORTAL_STATUS=self.portal.as_posix(),
            CAMPUS_AD_WARN=self.warn.as_posix(),
            CAMPUS_AD_QUARANTINE=self.quarantine.as_posix(),
            CAMPUS_AD_LOCK=(self.dir / 'lock').as_posix(),
        )
        self.env = env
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
        # WAN-only scoping: never touch lo, br-lan or inner wgtunnel packets
        self.assertIn('oifname != "lo" oifname != "br-lan" oifname != "wgtunnel" ip ttl set 128', text)
        self.assertIn('oifname != "lo" oifname != "br-lan" oifname != "wgtunnel" ip frag-off & 0x3fff == 0 ip id set numgen inc mod 65536', text)
        self.assertNotIn('campus_tcpts_strip', text, '默认平衡档不应启用会填入 10+ 连续 NOP 的 SYN 时间戳剥离')
        self.assertIn('iifname "br-lan" oifname != "lo" oifname != "br-lan" meta nfproto ipv6 counter drop', text)
        self.assertIn('udp dport 443 counter reject', text)
        self.assertNotIn('set campus_doh_ips4', text, '默认平衡档不应拦截客户端 DoH，以免破坏代理/VPN 并引发重试风暴')
        self.assertNotIn('campus_doh_block', text)
        self.assertNotIn('campus_uaproxy_redirect', text, '默认平衡档及未运行 uaproxy 时绝不能写入 80 重定向')
        dns_res = self.r.run('render-dnsmasq')
        self.assertEqual(dns_res.returncode, 0, dns_res.stderr.decode())
        dns_text = dns_res.stdout.decode('utf-8')
        self.assertEqual(dns_text, DEFAULT_DNSMASQ.read_text(encoding='utf-8'),
                         '仓库预渲染的 90-campus-antidetect.conf 必须与默认配置输出完全一致')
        self.assertNotIn('address=/dns.alidns.com/', dns_text)

    def test_default_apply_is_low_noise_and_neutralizes_stock_doh_on_boot(self):
        r = self.r
        r.set_uci('firewall.@defaults[0].flow_offloading', '1')
        r.set_uci('firewall.@defaults[0].flow_offloading_hw', '1')
        r.set_uci('dhcp.lan.ra', 'server')
        r.set_uci('https-dns-proxy.config.dnsmasq_config_update', '*')
        r.set_uci('https-dns-proxy.config.force_dns', '1')
        res = r.run('apply', '--boot')
        self.assertEqual(res.returncode, 0, res.stderr.decode())
        db = r.uci()
        self.assertEqual(db['firewall.@defaults[0].flow_offloading'], '0')
        self.assertEqual(db['firewall.@defaults[0].flow_offloading_hw'], '0')
        self.assertEqual(db['dhcp.lan.ra'], 'disabled')
        self.assertEqual(db['dhcp.lan.dhcpv6'], 'disabled')
        self.assertEqual(db['dhcp.@dnsmasq[0].noresolv'], '0')
        self.assertEqual(db['https-dns-proxy.config.dnsmasq_config_update'], '-')
        self.assertEqual(db['https-dns-proxy.config.force_dns'], '0')
        self.assertIn('doh-init disable', r.calls())
        self.assertIn('ua-init disable', r.calls())
        self.assertFalse(any(c.startswith('probe ') for c in r.calls()), '默认档不应触发任何外部 DoH 探测')
        r.reset_calls()
        self.assertEqual(r.run('apply').returncode, 0)
        self.assertEqual(r.run('check-health').returncode, 0)
        self.assertEqual(r.uci()['dhcp.@dnsmasq[0].noresolv'], '0')
        self.assertNotIn('server=127.', r.dnsmasq_conf.read_text(encoding='utf-8'))
        self.assertNotIn('campus_uaproxy_redirect', r.nft.read_text(encoding='utf-8'))
        self.assertNotIn('campus_tcpts_strip', r.nft.read_text(encoding='utf-8'))
        self.assertFalse(any(c.startswith('probe ') for c in r.calls()), '默认档稳态巡检不应发外部 DoH 探测')

    def test_doh_shutdown_errors_reach_caller_and_do_not_skip_disable(self):
        r = self.r
        for step, message in [('set', '写入'), ('commit', '提交'), ('disable', '禁用自启'), ('stop', '停止')]:
            with self.subTest(step=step):
                r.reset_calls()
                fault = r.dir / f'doh_{step}_fail'
                fault.touch()
                args = ['apply', '--boot'] if step != 'stop' else ['apply-dns']
                res = r.run(*args)
                fault.unlink()
                self.assertEqual(res.returncode, 3, res.stderr.decode())
                self.assertIn('doh-init disable', r.calls())
                self.assertEqual('doh-init stop' in r.calls(), step == 'stop')
                self.assertIn(message, r.warn.read_text(encoding='utf-8'))
                self.assertEqual(r.uci()['dhcp.@dnsmasq[0].noresolv'], '0')
        self.assertEqual(r.run('apply-dns').returncode, 0)
        self.assertFalse(r.warn.exists() and r.warn.read_text(encoding='utf-8').strip())

    def test_uaproxy_redirect_respects_wifi_lanonly_and_bypass_sets(self):
        self.r.set_uci('campus-antidetect.main.ua_rewrite', '1')
        res = self.r.run('render-nft', '--force-ua')
        self.assertEqual(res.returncode, 0, res.stderr.decode())
        text = res.stdout.decode('utf-8')
        self.assertIn('set campus_uaproxy_bypass4', text)
        self.assertIn('3.3.3.3', text)
        self.assertIn('10.0.0.0/8', text)
        self.assertIn('192.168.0.0/16', text)
        self.assertIn('meta mark & 0x50000000 == 0 ip daddr != @campus_uaproxy_bypass4 tcp dport { 80, 8080 } ct mark set ct mark | 0x20000000 counter redirect to :10880', text)

    def test_apply_disables_offload_and_starts_services_and_upstream_doh(self):
        self.r.set_uci('campus-antidetect.main.doh_block', '1')
        self.r.set_uci('campus-antidetect.main.ua_rewrite', '1')
        self.r.set_uci('campus-antidetect.main.upstream_doh', '1')
        self.r.set_uci('campus-antidetect.main.upstream_doh_provider', 'cn')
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

    def test_restart_and_disable_do_not_reenter_lock_but_manual_stop_cleans_up(self):
        r = self.r
        r.set_uci('campus-antidetect.main.ua_rewrite', '1')
        r.set_uci('campus-antidetect.main.upstream_doh', '1')
        self.assertEqual(r.run('apply').returncode, 0)
        self.assertNotIn('recursive lock', '\n'.join(r.calls()))
        self.assertEqual(r.calls().count('flock 9'), 1)
        self.assertIn('campus_uaproxy_redirect', r.nft.read_text(encoding='utf-8'))
        stopped = subprocess.run(self.sh + [r.ua_init.as_posix(), 'stop'], env=r.env,
                                 capture_output=True, timeout=15)
        self.assertEqual(stopped.returncode, 0, stopped.stderr)
        self.assertIn('flock -n 9', r.calls())
        self.assertNotIn('campus_uaproxy_redirect', r.nft.read_text(encoding='utf-8'))
        self.assertEqual(r.run('profile', 'compatible').returncode, 0)
        self.assertNotIn('recursive lock', '\n'.join(r.calls()))
        (r.dir / 'lock_busy').touch()
        r.reset_calls()
        self.assertEqual(r.run('apply').returncode, 4)
        self.assertEqual(r.calls(), ['flock 9'])

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux flock integration')
    def test_linux_flock_applies_only_after_release(self):
        import fcntl
        r = self.r
        r.set_uci('campus-antidetect.main.ua_rewrite', '1')
        self.assertEqual(r.run('apply', real_lock=True).returncode, 0)
        self.assertIn('campus_uaproxy_redirect', r.nft.read_text(encoding='utf-8'))
        with (r.dir / 'lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            # An independent stop can race the controller while holding
            # procd's own service lock. Its callback must never wait for us.
            stopped = subprocess.run(self.sh + [r.ua_init.as_posix(), 'stop'], env=r.env,
                                     capture_output=True, timeout=5)
            self.assertEqual(stopped.returncode, 0, stopped.stderr)
            self.assertIn('campus_uaproxy_redirect', r.nft.read_text(encoding='utf-8'))
        self.assertEqual(r.run('check-health', real_lock=True).returncode, 0)
        self.assertNotIn('campus_uaproxy_redirect', r.nft.read_text(encoding='utf-8'))

    def test_dns_validation_failure_preserves_wan_and_fails_whole_apply(self):
        r = self.r
        r.set_uci('campus-antidetect.main.upstream_doh', '1')
        r.dnsmasq_conf.write_bytes(DEFAULT_DNSMASQ.read_bytes())
        r.set_uci('dhcp.@dnsmasq[0].noresolv', '0')
        r.set_uci('dhcp.@dnsmasq[0].confdir', '/tmp/custom.d')
        (r.dir / 'dnsmasq_fail').touch()
        self.assertEqual(r.run('apply').returncode, 3)
        self.assertEqual(r.uci()['dhcp.@dnsmasq[0].noresolv'], '0')
        self.assertEqual(r.uci()['dhcp.@dnsmasq[0].confdir'], '/tmp/custom.d')
        self.assertEqual(r.dnsmasq_conf.read_bytes(), DEFAULT_DNSMASQ.read_bytes())
        self.assertNotIn('dnsmasq-init restart', r.calls())
        self.assertFalse((r.runtime / 'doh.ready').exists())
        self.assertTrue((r.runtime / 'dns.pending').exists())
        (r.dir / 'dnsmasq_fail').unlink()
        self.assertEqual(r.run('check-health').returncode, 0)
        self.assertFalse((r.runtime / 'dns.pending').exists())
        self.assertNotIn('配置校验失败', r.warn.read_text(encoding='utf-8'))

    def test_dns_commit_and_restart_failures_restore_old_configuration(self):
        r = self.r
        r.set_uci('campus-antidetect.main.upstream_doh', '1')
        self.assertEqual(r.run('apply-dns').returncode, 0)
        before = r.dnsmasq_conf.read_bytes()
        r.set_uci('campus-antidetect.main.upstream_doh', '0')
        for fault in ['dhcp_commit_fail_once', 'restart_fail_once']:
            with self.subTest(fault=fault):
                r.reset_calls()
                (r.dir / fault).touch()
                self.assertEqual(r.run('apply-dns').returncode, 3)
                self.assertEqual(r.uci()['dhcp.@dnsmasq[0].noresolv'], '1')
                self.assertEqual(r.dnsmasq_conf.read_bytes(), before)
                self.assertEqual((r.dir / 'live.conf').read_bytes(), before)
                self.assertNotIn('doh-init stop', r.calls())
                self.assertTrue((r.runtime / 'dns.pending').exists())
        self.assertEqual(r.run('apply-dns').returncode, 0)
        self.assertFalse((r.runtime / 'dns.pending').exists())
        self.assertEqual(r.uci()['dhcp.@dnsmasq[0].noresolv'], '0')
        self.assertIn('doh-init stop', r.calls())

    def test_runtime_dns_failure_and_recovery_without_restarting_proxy(self):
        r = self.r
        r.set_uci('campus-antidetect.main.upstream_doh', '1')
        r.set_uci('campus-antidetect.main.upstream_doh_provider', 'cn')
        (r.dir / 'probe_fail').touch()
        self.assertEqual(r.run('apply-dns').returncode, 0)
        self.assertTrue((r.dir / 'doh_running').exists())
        self.assertNotIn('server=127.', r.dnsmasq_conf.read_text(encoding='utf-8'))
        r.reset_calls()
        (r.dir / 'probe_fail').unlink()
        (r.dir / 'healthy').write_bytes(b'5054\n')
        self.assertEqual(r.run('check-health').returncode, 0)
        self.assertEqual(r.uci()['dhcp.@dnsmasq[0].noresolv'], '1')
        live = (r.dir / 'live.conf').read_text(encoding='utf-8')
        self.assertIn('server=127.0.0.1#5054', live)
        self.assertNotIn('#5053', live)
        self.assertNotIn('未通过解析检查', r.warn.read_text(encoding='utf-8'))
        self.assertEqual(r.run('check-health').returncode, 0)
        self.assertEqual(r.calls().count('dnsmasq-init restart'), 1, '健康状态不变时不应重启 DNS')
        (r.dir / 'probe_fail').touch()
        self.assertEqual(r.run('check-health').returncode, 0)
        self.assertEqual(r.uci()['dhcp.@dnsmasq[0].noresolv'], '0')
        self.assertNotIn('server=127.', (r.dir / 'live.conf').read_text(encoding='utf-8'))
        self.assertFalse((r.runtime / 'doh.ready').exists())
        (r.dir / 'probe_fail').unlink()
        self.assertEqual(r.run('check-health').returncode, 0)
        (r.dir / 'doh_running').unlink()
        self.assertEqual(r.run('check-health').returncode, 0)
        self.assertEqual(r.uci()['dhcp.@dnsmasq[0].noresolv'], '0')
        self.assertNotIn('doh-init restart', r.calls())

    def test_skip_dns_probe_avoids_network_probe_while_catching_process_crash(self):
        r = self.r
        r.set_uci('campus-antidetect.main.upstream_doh', '1')
        r.set_uci('campus-antidetect.main.upstream_doh_provider', 'alidns')
        self.assertEqual(r.run('apply-dns').returncode, 0)
        self.assertEqual(r.uci()['dhcp.@dnsmasq[0].noresolv'], '1')
        live = (r.dir / 'live.conf').read_text(encoding='utf-8')
        self.assertIn('server=127.0.0.1#5053', live)
        self.assertNotIn('#5054', live)
        r.reset_calls()
        self.assertEqual(r.run('check-health', '--skip-dns-probe').returncode, 0)
        self.assertFalse(any(c.startswith('probe ') for c in r.calls()),
                         '稳态 --skip-dns-probe 巡检不应发远端 DoH 探针')
        # 代理进程崩溃时，即使带 --skip-dns-probe 也必须立刻本地回退普通 WAN DNS
        (r.dir / 'doh_running').unlink()
        self.assertEqual(r.run('check-health', '--skip-dns-probe').returncode, 0)
        self.assertEqual(r.uci()['dhcp.@dnsmasq[0].noresolv'], '0')
        self.assertFalse((r.runtime / 'doh.ready').exists())

    def test_fast_check_revalidates_each_active_doh_listener(self):
        r = self.r
        r.set_uci('campus-antidetect.main.upstream_doh', '1')
        r.set_uci('campus-antidetect.main.upstream_doh_provider', 'cn')
        healthy = r.dir / 'healthy'
        listeners = r.dir / 'listeners'
        ready = r.runtime / 'doh.ready'
        healthy.write_bytes(b'5054\n')
        self.assertEqual(r.run('apply-dns').returncode, 0)
        self.assertEqual(ready.read_text().strip(), '5054')
        r.reset_calls()
        self.assertEqual(r.run('check-health', '--skip-dns-probe').returncode, 0)
        self.assertFalse(any(c.startswith('probe ') for c in r.calls()))
        # 5054 disappears, while 5053 is still running and has recovered.
        listeners.write_bytes(b'5053\n')
        healthy.unlink()
        self.assertFalse(json.loads(r.run('status').stdout)['runtime']['doh_healthy'])
        self.assertEqual(r.run('check-health', '--skip-dns-probe').returncode, 0)
        self.assertIn('probe 5053', r.calls())
        self.assertEqual(ready.read_text().strip(), '5053')
        live = (r.dir / 'live.conf').read_text(encoding='utf-8')
        self.assertIn('server=127.0.0.1#5053', live)
        self.assertNotIn('#5054', live)
        # Both were active, then one disappeared. Keep only the surviving listener.
        listeners.unlink()
        self.assertEqual(r.run('check-health').returncode, 0)
        self.assertEqual(ready.read_text().strip(), '5053 5054')
        listeners.write_bytes(b'5054\n')
        self.assertEqual(r.run('check-health', '--skip-dns-probe').returncode, 0)
        self.assertEqual(ready.read_text().strip(), '5054')
        # An unrelated process bound to the same port must not receive DNS queries.
        (r.dir / 'wrong_doh_owner').touch()
        r.reset_calls()
        self.assertEqual(r.run('check-health', '--skip-dns-probe').returncode, 0)
        self.assertFalse(any(c.startswith('probe ') for c in r.calls()))
        self.assertFalse(ready.exists())
        self.assertEqual(r.uci()['dhcp.@dnsmasq[0].noresolv'], '0')
        self.assertNotIn('server=127.', (r.dir / 'live.conf').read_text(encoding='utf-8'))

    def test_watch_uses_uptime_across_wall_clock_changes(self):
        r = self.r
        r.set_uci('campus-antidetect.main.upstream_doh', '1')
        # Each simulated wake provides uptime and wall time. Cross the longest
        # possible interval after a rollback, then jump the wall clock forward.
        (r.dir / 'watch-times').write_bytes(
            b'100.85 1800000000\n115.01 1799996415\n835.02 1799997135\n850.18 1800009000\n')
        res = r.run('watch')
        self.assertEqual(res.returncode, 0, res.stderr.decode())
        self.assertEqual([c for c in r.calls() if c.startswith(('tick ', 'probe '))],
                         ['probe 5053', 'tick 100.85', 'tick 115.01', 'tick 835.02', 'probe 5053', 'tick 850.18'])

    def test_runtime_ua_listener_and_cold_boot_cleanup(self):
        r = self.r
        r.set_uci('campus-antidetect.main.ua_rewrite', '1')
        r.set_uci('campus-antidetect.main.upstream_doh', '1')
        self.assertEqual(r.run('apply').returncode, 0)
        r.reset_calls()
        (r.dir / 'ua_running').unlink()
        self.assertEqual(r.run('check-health').returncode, 0)
        self.assertNotIn('campus_uaproxy_redirect', r.nft.read_text(encoding='utf-8'))
        (r.dir / 'ua_running').touch()
        for fault in ['wrong_listener', 'no_listener']:
            (r.dir / fault).touch()
            self.assertEqual(r.run('check-health').returncode, 0)
            self.assertNotIn('campus_uaproxy_redirect', r.nft.read_text(encoding='utf-8'))
            (r.dir / fault).unlink()
        self.assertEqual(r.run('check-health').returncode, 0)
        self.assertIn('campus_uaproxy_redirect', r.nft.read_text(encoding='utf-8'))
        self.assertEqual(r.calls().count('fw4 -q reload'), 2)
        self.assertNotIn('ua-init restart', r.calls())
        r.reset_calls()
        self.assertEqual(r.run('prepare-boot').returncode, 0)
        self.assertNotIn('campus_uaproxy_redirect', r.nft.read_text(encoding='utf-8'))
        self.assertNotIn('server=127.', r.dnsmasq_conf.read_text(encoding='utf-8'))
        self.assertEqual(r.uci()['dhcp.@dnsmasq[0].noresolv'], '0')
        self.assertNotIn('fw4 -q reload', r.calls())
        self.assertNotIn('dnsmasq-init restart', r.calls())

    def test_boot_repairs_interrupted_dns_switch_and_disabled_hotplug_is_noop(self):
        r = self.r
        r.set_uci('dhcp.@dnsmasq[0].confdir', r.dnsmasq_dir.as_posix())
        r.set_uci('dhcp.@dnsmasq[0].noresolv', '1')
        self.assertFalse(r.dnsmasq_conf.exists())
        self.assertEqual(r.run('prepare-boot').returncode, 0)
        self.assertEqual(r.uci()['dhcp.@dnsmasq[0].noresolv'], '0')
        r.set_uci('campus-antidetect.main.upstream_doh', '0')
        r.set_uci('dhcp.@dnsmasq[0].confdir', '/custom')
        self.assertEqual(r.run('refresh-dns-bypass').returncode, 0)
        self.assertEqual(r.uci()['dhcp.@dnsmasq[0].confdir'], '/custom')
        self.assertNotIn('dnsmasq-init restart', r.calls())

    def test_failed_firewall_reload_rolls_back_and_retries(self):
        r = self.r
        r.set_uci('campus-antidetect.main.ua_rewrite', '1')
        r.nft.write_bytes(DEFAULT_NFT.read_bytes())
        (r.dir / 'fw4_fail').touch()
        (r.dir / 'firewall_fail').touch()
        self.assertEqual(r.run('apply').returncode, 3)
        self.assertEqual(r.nft.read_bytes(), DEFAULT_NFT.read_bytes())
        self.assertTrue((r.runtime / 'fw.pending').exists())
        self.assertIn('firewall-init reload', r.calls())
        (r.dir / 'firewall_fail').unlink()
        self.assertEqual(r.run('apply-nft').returncode, 0)
        self.assertFalse((r.runtime / 'fw.pending').exists())
        self.assertNotIn('防火墙重载失败', r.warn.read_text(encoding='utf-8'))
        self.assertIn('campus_uaproxy_redirect', r.nft.read_text(encoding='utf-8'))
        self.assertEqual(r.calls().count('firewall-init reload'), 2)

    def test_offload_only_change_reloads_even_with_identical_nft(self):
        r = self.r
        r.nft.write_bytes(DEFAULT_NFT.read_bytes())
        r.set_uci('campus-antidetect.main.ua_rewrite', '0')
        r.set_uci('campus-antidetect.main.upstream_doh', '0')
        r.set_uci('firewall.@defaults[0].flow_offloading', '1')
        (r.dir / 'fw4_fail').touch()
        (r.dir / 'firewall_fail').touch()
        self.assertEqual(r.run('apply').returncode, 3)
        self.assertEqual(r.nft.read_bytes(), DEFAULT_NFT.read_bytes())
        self.assertEqual(r.uci()['firewall.@defaults[0].flow_offloading'], '0')
        (r.dir / 'fw4_fail').unlink()
        self.assertEqual(r.run('check-health').returncode, 0)
        self.assertEqual(r.run('check-health').returncode, 0)
        self.assertEqual(r.calls().count('fw4 -q reload'), 2)
        self.assertFalse((r.runtime / 'fw.pending').exists())

    def test_decimal_options_survive_json_and_rendering(self):
        r = self.r
        res = r.run('configure', 'synrate_limit=040', 'synrate_burst=00100',
                    'ua_listen_port=010880', 'flowcap_limit=0300', 'ua_ports=080 80 08080')
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(r.uci()['campus-antidetect.main.synrate_limit'], '40')
        self.assertEqual(r.uci()['campus-antidetect.main.ua_ports'], '80 8080')
        r.set_uci('campus-antidetect.main.synrate_limit', '0040')
        cfg = json.loads(r.run('status').stdout)['config']
        self.assertEqual([cfg[k] for k in ('synrate_limit', 'synrate_burst', 'ua_listen_port', 'flowcap_limit')],
                         [40, 100, 10880, 300])
        self.assertIn(b'over 40/second burst 100', r.run('render-nft').stdout)

    def test_doh_and_uaproxy_fail_safe_fallbacks(self):
        # 模拟先前曾启用 DoH（noresolv=1），随后代理启动失败，必须主动回退 noresolv=0 防止断网
        self.r.set_uci('campus-antidetect.main.ua_rewrite', '1')
        self.r.set_uci('campus-antidetect.main.upstream_doh', '1')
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
        self.r.set_uci('campus-antidetect.main.upstream_doh', '1')
        self.r.run('apply')
        self.r.reset_calls()
        self.r.resolv.write_text('nameserver 10.2.3.4\n', encoding='utf-8', newline='\n')
        res = self.r.run('refresh-dns-bypass')
        self.assertEqual(res.returncode, 0, res.stderr.decode())
        dns_text = self.r.dnsmasq_conf.read_text(encoding='utf-8')
        self.assertIn('server=/edu.cn/10.2.3.4', dns_text)
        self.assertNotIn('10.1.1.1', dns_text)
        self.assertIn('dnsmasq-init restart', self.r.calls())
        self.assertEqual((self.r.dir / 'live.conf').read_text(encoding='utf-8'), dns_text)
        self.assertEqual(self.r.run('refresh-dns-bypass').returncode, 0)
        self.assertEqual(self.r.calls().count('dnsmasq-init restart'), 1)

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
        self.r.set_uci('campus-antidetect.main.ua_rewrite', '1')
        self.r.set_uci('campus-antidetect.main.upstream_doh', '1')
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
        self.assertIs(data['runtime']['doh_healthy'], True)
        self.assertIs(data['runtime']['fw_reload_pending'], False)
        self.assertIs(data['runtime']['dns_reload_pending'], False)
        self.assertEqual(data['counters']['ttl_postrouting'], {'loaded': True, 'packets': 125})
        self.assertEqual(data['counters']['tcpts_strip'], {'loaded': True, 'packets': 33})
        self.assertEqual(data['counters']['uaproxy_redirect'], {'loaded': True, 'packets': 19})
        self.assertEqual(data['counters']['stun_block'], {'loaded': False, 'packets': 0})
        self.assertEqual(len(data['clients']), 2)
        self.assertEqual(data['runtime']['uaproxy_stats']['http_rewritten'], 19)
        self.assertEqual(data['portal']['state'], 'online')
        self.assertIsInstance(data['now'], int)
        self.assertGreater(data['now'], 0)

    def test_empty_zombie_chains_not_loaded_and_pruned_after_reload(self):
        r = self.r
        (r.dir / 'nft_table_out').write_text(
            'table inet fw4 {\n'
            '\tset campus_flowtab4 {\n'
            '\t\ttype ipv4_addr\n'
            '\t}\n'
            '\tset campus_uaproxy_bypass4 {\n'
            '\t\ttype ipv4_addr\n'
            '\t}\n'
            '\tchain campus_ttl_postrouting {\n'
            '\t\ttype filter hook postrouting priority mangle + 10; policy accept;\n'
            '\t\toifname != "lo" oifname != "br-lan" ip ttl set 128 counter packets 42 bytes 3360\n'
            '\t}\n'
            '\tchain campus_uaproxy_redirect {\n'
            '\t\ttype nat hook prerouting priority dstnat + 7; policy accept;\n'
            '\t}\n'
            '\tchain campus_tcpts_strip {\n'
            '\t\ttype filter hook postrouting priority mangle + 8; policy accept;\n'
            '\t}\n'
            '\tchain campus_flowcap {\n'
            '\t\ttype filter hook forward priority filter - 7; policy accept;\n'
            '\t}\n'
            '\tchain wifi_lanonly_forward {\n'
            '\t\ttype filter hook forward priority filter - 20; policy accept;\n'
            '\t}\n'
            '\tchain campus_custom_other {\n'
            '\t\ttype filter hook forward priority filter; policy accept;\n'
            '\t}\n'
            '}\n', encoding='utf-8', newline='\n')

        # 1) 仅有 hook 声明而无规则的空链壳不得误判为 loaded
        st = json.loads(r.run('status').stdout.decode('utf-8'))
        self.assertEqual(st['counters']['ttl_postrouting'], {'loaded': True, 'packets': 42})
        self.assertEqual(st['counters']['uaproxy_redirect'], {'loaded': False, 'packets': 0})
        self.assertEqual(st['counters']['tcpts_strip'], {'loaded': False, 'packets': 0})
        self.assertEqual(st['counters']['flowcap'], {'loaded': False, 'packets': 0})

        # 2) fw4 reload 失败时不得删链
        (r.dir / 'fw4_fail').touch()
        (r.dir / 'firewall_fail').touch()
        r.reset_calls()
        self.assertEqual(r.run('profile', 'balanced').returncode, 3)
        self.assertFalse(any(c.startswith('nft delete ') for c in r.calls()))
        (r.dir / 'fw4_fail').unlink()
        (r.dir / 'firewall_fail').unlink()

        # 3) 切回 balanced 成功后自动删除已移除的本模块空链和空集合，且先删链后删集合，不误删无关链
        r.reset_calls()
        res = r.run('profile', 'balanced')
        self.assertEqual(res.returncode, 0, res.stderr.decode())
        calls = r.calls()
        self.assertIn('nft flush chain inet fw4 campus_uaproxy_redirect', calls)
        self.assertIn('nft delete chain inet fw4 campus_uaproxy_redirect', calls)
        self.assertIn('nft delete chain inet fw4 campus_tcpts_strip', calls)
        self.assertIn('nft delete chain inet fw4 campus_flowcap', calls)
        self.assertIn('nft delete set inet fw4 campus_uaproxy_bypass4', calls)
        self.assertIn('nft delete set inet fw4 campus_flowtab4', calls)
        self.assertLess(calls.index('nft delete chain inet fw4 campus_uaproxy_redirect'),
                        calls.index('nft delete set inet fw4 campus_uaproxy_bypass4'))
        self.assertLess(calls.index('nft delete chain inet fw4 campus_flowcap'),
                        calls.index('nft delete set inet fw4 campus_flowtab4'))
        self.assertNotIn('nft delete chain inet fw4 campus_ttl_postrouting', calls)
        self.assertNotIn('nft delete chain inet fw4 wifi_lanonly_forward', calls)
        self.assertNotIn('nft delete chain inet fw4 campus_custom_other', calls)


class FileAndWorkflowTests(unittest.TestCase):
    def test_portal_status_path_matches_actual_writer(self):
        src = ROOT / 'files/usr/share/campus-portal'
        control = (src / 'control.uc').read_text(encoding='utf-8')
        worker = (src / 'worker.uc').read_text(encoding='utf-8')
        directory = re.search(r"const DIR = '([^']+)'", control)[1]
        suffix = re.search(r"save_file\(DIR \+ '(/status)'", worker)[1]
        default = re.search(r'PORTAL_STATUS=\$\{CAMPUS_AD_PORTAL_STATUS:-([^}]+)}', CTL.read_text(encoding='utf-8'))[1]
        self.assertEqual(default, directory + suffix)

    def test_procd_registers_health_monitor_and_early_cleanup(self):
        sh = shell()
        if not sh:
            self.skipTest('requires ash/dash')
        with tempfile.TemporaryDirectory(prefix='campus-watch-') as tmp:
            script = Path(tmp) / 'init.sh'
            script.write_text(INIT_AD.read_text(encoding='utf-8') + r'''
CTL=/bin/sh
procd_open_instance() { echo open; }
procd_set_param() { echo "set $*"; }
procd_close_instance() { echo close; }
[ "$USE_PROCD" = 1 ] || exit 1
start_service
''', encoding='utf-8', newline='\n')
            res = subprocess.run(sh + [script.as_posix()], capture_output=True, timeout=5)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn(b'set command /bin/sh watch', res.stdout)
            self.assertIn(b'set respawn ', res.stdout)
        guard = (DEFAULTS.parent / '89-campus-fw4guard').read_text(encoding='utf-8')
        self.assertLess(guard.index('ctl prepare-boot'), guard.index('ruleset=$(fw4 print'))
        self.assertIn('ifupdate', HOTPLUG.read_text(encoding='utf-8'))

    def test_luci_displays_real_failure_states(self):
        res = subprocess.run(['node', str(ROOT / 'tests/test_campus_antidetect_web.cjs')],
                             capture_output=True, timeout=10)
        self.assertEqual(res.returncode, 0, res.stderr.decode())

    def test_current_documentation_matches_overlay(self):
        readme = (ROOT / 'README.md').read_text(encoding='utf-8').split('代码仓库：')[0]
        version = re.search(r'echo "([^"]+)" > /etc/campus-fix-version', BANNER.read_text(encoding='utf-8'))[1]
        self.assertIn('应显示 ' + version, readme)
        self.assertIn('简体中文 + v' + version, readme)
        self.assertNotIn('目前未集成 DoH 域名/IP 名单', readme)
        for name in re.findall(r'\d{2}-campus-[a-z0-9-]+\.nft', readme):
            self.assertTrue((DEFAULT_NFT.parent / name).is_file(), name)
        self.assertIn(DEFAULT_NFT.name, readme.split('## 固件文件清单')[1])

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

    def test_wan_hygiene_disables_router_tcp_timestamps(self):
        hygiene = (ROOT / 'files/etc/uci-defaults/97-campus-wan-hygiene').read_text(encoding='utf-8')
        self.assertIn('net.ipv4.tcp_timestamps=0', hygiene)
        self.assertNotIn('net.ipv4.tcp_timestamps=1', hygiene)

    def test_build_workflow_integrates_uaproxy_doh_and_checks(self):
        build = (ROOT / '.github/workflows/build.yml').read_text(encoding='utf-8')
        self.assertIn('go test -v ./...', build)
        self.assertIn('GOOS=linux GOARCH=mipsle GOMIPS=softfloat', build)
        self.assertIn('PKGS="$PKGS https-dns-proxy"', build)
        self.assertIn('python3 tests/test_campus_antidetect.py', build)
        self.assertIn('--render-strict', build)
        self.assertIn('unshare --net python3 tests/test_proxy_isolation.py', build)
        self.assertIn('www/luci-static/resources/view/campus-antidetect-v4.js', build)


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
