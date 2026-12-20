"""WiFi WireGuard 加密隧道（wifi-wgtunnel）回归测试。

python tests/test_wifi_wgtunnel.py
用 BusyBox ash / dash 实跑 /usr/libexec/wifi-wgtunnel/ctl，uci、wg、iwinfo、nft、fw4、ubus、
ifup/ifdown、ping 用桩函数模拟；
CI 另用 --render-bridge / --render-inet 输出规则交给真实 Linux nft -c 校验。
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from test_lan_transfer import shell

ROOT = Path(__file__).resolve().parents[1]
CTL = ROOT / 'files/usr/libexec/wifi-wgtunnel/ctl'
CFG = ROOT / 'files/etc/config/wifi-wgtunnel'
LIST_FILE = ROOT / 'files/etc/wifi-wgtunnel.list'
BRIDGE_NFT = ROOT / 'files/etc/wifi-wgtunnel.nft'
INET_NFT = ROOT / 'files/etc/nftables.d/45-wifi-wgtunnel.nft'
NET_HOTPLUG = ROOT / 'files/etc/hotplug.d/net/65-wifi-wgtunnel'
IFACE_HOTPLUG = ROOT / 'files/etc/hotplug.d/iface/65-wifi-wgtunnel'
DEFAULTS = ROOT / 'files/etc/uci-defaults/86-wifi-wgtunnel'
FW4GUARD = ROOT / 'files/etc/uci-defaults/89-campus-fw4guard'
BANNER = ROOT / 'files/etc/uci-defaults/99-campus-fix-banner'
VIEW = ROOT / 'files/www/luci-static/resources/view/wifi-wgtunnel-v1.js'
MENU = ROOT / 'files/usr/share/luci/menu.d/luci-app-wifi-wgtunnel.json'
ACL = ROOT / 'files/usr/share/rpcd/acl.d/luci-app-wifi-wgtunnel.json'
DOC = ROOT / 'docs/wifi-wgtunnel.md'
WORKFLOW = ROOT / '.github/workflows/build.yml'

PRIV_KEY = 'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA='
PUB_KEY = 'BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB='
PEER_KEY = 'CCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCC='
PSK_KEY = 'DDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDD='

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
	awk -v k="$k" 'index($0, k "=") != 1 && index($0, k ".") != 1' "$STATE/uci.db" > "$STATE/uci.db.tmp" && mv "$STATE/uci.db.tmp" "$STATE/uci.db"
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
			if [ "$1" = wireless ]; then
				cat "$STATE/wireless"
				return 0
			fi
			awk -v p="$1" 'index($0, p ".") == 1 || index($0, p "=") == 1 {
				eq = index($0, "=")
				k = substr($0, 1, eq - 1)
				v = substr($0, eq + 1)
				if (index($0, p "=") == 1) print k "=" v
				else print k "='\''" v "'\''"
			}' "$STATE/uci.db"
			;;
		set|add_list)
			uci_set_one "$1"
			;;
		delete)
			uci_del_one "$1"
			;;
		commit)
			cp "$STATE/uci.db" "$STATE/uci.committed"
			echo "uci commit $1" >> "$STATE/calls"
			;;
		revert)
			[ -f "$STATE/uci.committed" ] && cp "$STATE/uci.committed" "$STATE/uci.db"
			echo "uci revert $1" >> "$STATE/calls"
			;;
		batch)
			while IFS= read -r line; do
				line=$(printf '%s' "$line" | sed 's/^[[:space:]]*//')
				[ -n "$line" ] || continue
				case "$line" in \#*) continue ;; esac
				op=${line%% *}
				rest=${line#* }
				case "$op" in
					set|add_list) uci_set_one "$rest" || return 1 ;;
					delete) uci_del_one "$rest" ;;
					commit)
						cp "$STATE/uci.db" "$STATE/uci.committed"
						echo "uci commit $rest" >> "$STATE/calls"
						;;
				esac
			done
			;;
	esac
}
iwinfo() {
	f="$STATE/iw/$1"
	[ -f "$f" ] || return 1
	case "$2" in
		info) cat "$f" ;;
		assoclist) cat "$f.assoc" 2>/dev/null ;;
	esac
}
wg() {
	echo "wg $*" >> "$STATE/calls"
	case "$1" in
		genkey)
			printf '%s\n' "${FAKE_WG_PRIV:-AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=}"
			;;
		pubkey)
			read -r _priv
			printf '%s\n' "${FAKE_WG_PUB:-BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB=}"
			;;
		show)
			[ -f "$STATE/wg_dump" ] && cat "$STATE/wg_dump"
			;;
	esac
}
nft() {
	echo "nft $*" >> "$STATE/calls"
	case "$1 $2" in
		"-c -f")
			cp "$3" "$STATE/last_checked.nft"
			if [ -f "$STATE/nft_fail_bridge" ] && grep -q 'table bridge wifi_wgtunnel {' "$3"; then return 1; fi
			if [ -f "$STATE/nft_fail_inet" ] && grep -q 'wifi_wgtunnel_dns_dnat' "$3"; then return 1; fi
			return 0
			;;
		"list table")
			if [ "$3" = bridge ] && [ "$4" = wifi_wgtunnel ]; then
				[ -f "$STATE/bridge_active" ]
				return $?
			fi
			if [ "$3" = inet ] && [ "$4" = fw4 ]; then
				[ -f "$STATE/nft_fw4_out" ] && cat "$STATE/nft_fw4_out"
				return 0
			fi
			;;
	esac
	return 0
}
fw4() {
	echo "fw4 $*" >> "$STATE/calls"
	[ ! -f "$STATE/fw4_fail" ]
}
ubus() {
	echo "ubus $*" >> "$STATE/calls"
	return 0
}
ifup() {
	echo "ifup $*" >> "$STATE/calls"
	mkdir -p "$WIFI_WGT_NET/$1"
	return 0
}
ifdown() {
	echo "ifdown $*" >> "$STATE/calls"
	rm -rf "$WIFI_WGT_NET/$1"
	return 0
}
ping() {
	echo "ping $*" >> "$STATE/calls"
	if [ -f "$STATE/ping_ok" ]; then
		echo "64 bytes from 223.5.5.5: seq=0 ttl=115 time=24.8 ms"
		return 0
	fi
	echo "100% packet loss"
	return 1
}
date() {
	if [ "$1" = "+%s" ] && [ -n "${FAKE_NOW:-}" ]; then
		printf '%s\n' "$FAKE_NOW"
	else
		command date "$@"
	fi
}
logger() {
	echo "log $*" >> "$STATE/calls"
}
flock() {
	return 0
}
'''

WIRELESS = """wireless.radio0=wifi-device
wireless.radio0.disabled='1'
wireless.default_radio0=wifi-iface
wireless.default_radio0.device='radio0'
wireless.default_radio0.mode='ap'
wireless.default_radio0.ssid='OpenWrt'
wireless.radio1=wifi-device
wireless.default_radio1=wifi-iface
wireless.default_radio1.device='radio1'
wireless.default_radio1.mode='ap'
wireless.default_radio1.ssid='91'
wireless.guest=wifi-iface
wireless.guest.device='radio1'
wireless.guest.mode='ap'
wireless.guest.ssid='CampusGuest'
wireless.sta=wifi-iface
wireless.sta.device='radio1'
wireless.sta.mode='sta'
wireless.sta.ssid='upstream'
"""


def iw_info(ssid, mode='Master'):
    essid = f'"{ssid}"' if ssid is not None else 'unknown'
    return f'xx  ESSID: {essid}\n          Access Point: 28:D1:27:BA:70:38\n          Mode: {mode}  Channel: 36 (5.180 GHz)\n'


def initial_uci_lines():
    lines = ['wifi-wgtunnel.main=main']
    for raw in CFG.read_text(encoding='utf-8').splitlines():
        s = raw.strip()
        if s.startswith('option '):
            _, key, val = s.split(' ', 2)
            val = val.strip().strip("'")
            lines.append(f'wifi-wgtunnel.main.{key}={val}')
    return '\n'.join(lines) + '\n'


class FakeRouter:
    def __init__(self, sh, temp):
        self.sh = sh
        self.dir = Path(temp)
        for sub in ['net', 'iw', 'run']:
            (self.dir / sub).mkdir()
        (self.dir / 'wireless').write_text(WIRELESS, encoding='utf-8', newline='\n')
        db = initial_uci_lines()
        (self.dir / 'uci.db').write_text(db, encoding='utf-8', newline='\n')
        (self.dir / 'uci.committed').write_text(db, encoding='utf-8', newline='\n')
        self.list = self.dir / 'wifi-wgtunnel.list'
        self.lanonly_list = self.dir / 'wifi-lanonly.list'
        self.bridge_nft = self.dir / 'wifi-wgtunnel.nft'
        self.inet_nft = self.dir / '45-wifi-wgtunnel.nft'
        self.cfg_file = self.dir / 'wifi-wgtunnel.cfg'
        self.bridge_nft.write_text('# default\n', encoding='utf-8', newline='\n')
        self.inet_nft.write_text('# default\n', encoding='utf-8', newline='\n')
        self.cfg_file.write_text(CFG.read_text(encoding='utf-8'), encoding='utf-8', newline='\n')
        self.add_iface('lan1', None, wireless=False)

    def add_iface(self, name, ssid, wireless=True, mode='Master', stations=0):
        (self.dir / 'net' / name).mkdir(exist_ok=True)
        if wireless:
            (self.dir / 'net' / name / 'phy80211').mkdir(exist_ok=True)
            (self.dir / 'iw' / name).write_text(iw_info(ssid, mode).replace('xx', name, 1), encoding='utf-8', newline='\n')
            (self.dir / 'iw' / f'{name}.assoc').write_text(
                ''.join(f'AA:BB:CC:DD:EE:{i:02X}  -42 dBm / -95 dBm (SNR 53)  10 ms ago\n' for i in range(stations)),
                encoding='utf-8', newline='\n')

    def uci(self):
        out = {}
        for line in (self.dir / 'uci.db').read_text(encoding='utf-8').splitlines():
            if '=' in line:
                k, v = line.split('=', 1)
                out[k] = v
        return out

    def calls(self):
        f = self.dir / 'calls'
        return f.read_text(encoding='utf-8').splitlines() if f.exists() else []

    def reset_calls(self):
        (self.dir / 'calls').unlink(missing_ok=True)

    def run(self, *args, extra_env=None):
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
            STATE=self.dir.as_posix(),
            WIFI_WGT_LIST=self.list.as_posix(),
            WIFI_WGT_LANONLY_LIST=self.lanonly_list.as_posix(),
            WIFI_WGT_BRIDGE_NFT=self.bridge_nft.as_posix(),
            WIFI_WGT_INET_NFT=self.inet_nft.as_posix(),
            WIFI_WGT_NET=(self.dir / 'net').as_posix(),
            WIFI_WGT_RUN_DIR=(self.dir / 'run').as_posix(),
            WIFI_WGT_LOCK=(self.dir / 'run/lock').as_posix(),
            WIFI_WGT_CFG_FILE=self.cfg_file.as_posix(),
            FAKE_WG_PRIV=PRIV_KEY,
            FAKE_WG_PUB=PUB_KEY,
        )
        if extra_env:
            env.update(extra_env)
        return subprocess.run(self.sh + [script.as_posix(), *args], capture_output=True, env=env, timeout=30)


class CtlTests(unittest.TestCase):
    def setUp(self):
        self.sh = shell()
        if not self.sh:
            self.skipTest('需要 busybox ash 或 dash')
        temp = tempfile.TemporaryDirectory(prefix='wifi-wgtunnel-')
        self.addCleanup(temp.cleanup)
        self.r = FakeRouter(self.sh, temp.name)
        self.r.add_iface('phy1-ap0', '91', stations=2)
        self.r.add_iface('phy1-ap1', 'CampusGuest', stations=1)
        self.r.add_iface('phy1-sta0', 'upstream', mode='Client')

    def _configure_valid(self, enabled='1', killswitch='1', host='1.2.3.4', dns='119.29.29.29', psk=PSK_KEY):
        args = [
            'configure',
            f'enabled={enabled}',
            f'killswitch={killswitch}',
            f'private_key={PRIV_KEY}',
            'address=10.66.66.2/32',
            f'peer_public_key={PEER_KEY}',
            f'endpoint_host={host}',
            'endpoint_port=51820',
            f'tunnel_dns={dns}',
            'mtu=1380',
            'keepalive=25',
            'table_id=210',
        ]
        if psk:
            args.append(f'preshared_key={psk}')
        return self.r.run(*args)

    def test_genkey_and_status_never_leaks_private_key(self):
        res = self.r.run('genkey')
        self.assertEqual(res.returncode, 0, res.stderr.decode())
        gen = json.loads(res.stdout.decode('utf-8'))
        self.assertEqual(gen['public_key'], PUB_KEY)
        self.assertEqual(self.r.uci()['wifi-wgtunnel.main.private_key'], PRIV_KEY)

        res = self.r.run('configure', f'preshared_key={PSK_KEY}')
        self.assertEqual(res.returncode, 0, res.stderr.decode())
        st_res = self.r.run('status')
        self.assertEqual(st_res.returncode, 0, st_res.stderr.decode())
        raw = st_res.stdout.decode('utf-8')
        self.assertNotIn(PRIV_KEY, raw, 'status JSON 绝不能回传明文私钥')
        self.assertNotIn(PSK_KEY, raw, 'status JSON 绝不能回传预共享密钥')
        st = json.loads(raw)
        self.assertTrue(st['config']['has_private_key'])
        self.assertTrue(st['config']['has_preshared_key'])
        self.assertEqual(st['config']['public_key'], PUB_KEY)
        self.assertFalse(st['config']['enabled'])

    def test_configure_validation_rejects_bad_inputs_and_reverts(self):
        bad_cases = [
            ('enabled=2', '仅支持 0 或 1'),
            ('private_key=short', '私钥格式无效'),
            ('peer_public_key=bad==', '服务端公钥格式无效'),
            ('preshared_key=bad', '预共享密钥格式无效'),
            ('address=999.1.1.1/32', '隧道地址无效'),
            ('address=10.0.0.1/33', '隧道地址无效'),
            ('endpoint_host=bad host!', '服务端地址无效'),
            ('endpoint_port=70000', '1-65535'),
            ('mtu=1200', '1280-1500'),
            ('keepalive=999', '0-600'),
            ('tunnel_dns=not-an-ip', '合法 IPv4'),
            ('table_id=50', '100-250'),
            ('unknown_key=1', '不支持的配置项'),
            ('enabled=1', '填全本机私钥'),
        ]
        before = self.r.uci()
        for kv, msg in bad_cases:
            res = self.r.run('configure', kv)
            self.assertEqual(res.returncode, 2, f'{kv} 应返回 2，实际 {res.returncode}')
            self.assertIn(msg, res.stderr.decode('utf-8'))
            self.assertEqual(self.r.uci(), before, f'{kv} 失败后应回滚 UCI')

    def test_enable_and_select_ssid_configures_wg_pbr_dns_and_killswitch(self):
        res = self._configure_valid()
        self.assertEqual(res.returncode, 0, res.stderr.decode())
        db = self.r.uci()
        self.assertEqual(db['network.wgtunnel.proto'], 'wireguard')
        self.assertEqual(db['network.wgtunnel.defaultroute'], '0')
        self.assertEqual(db['network.wgtunnel.peerdns'], '0')
        self.assertEqual(db['network.wgtunnel.addresses'], '10.66.66.2/32')
        self.assertEqual(db['network.wgtunnel_peer.public_key'], PEER_KEY)
        self.assertEqual(db['network.wgtunnel_peer.preshared_key'], PSK_KEY)
        self.assertEqual(db['network.wgtunnel_peer.allowed_ips'], '0.0.0.0/0')
        self.assertEqual(db['network.wgtunnel_peer.route_allowed_ips'], '0')
        self.assertEqual(db['network.wgtunnel_default.table'], '210')
        self.assertEqual(db['network.wgtunnel_mark.mark'], '0x10000000/0x10000000')
        self.assertEqual(db['network.wgtunnel_mark.lookup'], '210')
        self.assertEqual(db['firewall.wgtunnel'], 'zone')
        self.assertEqual(db['firewall.wgtunnel.masq'], '1')
        self.assertEqual(db['firewall.wgtunnel.mtu_fix'], '1')
        self.assertEqual(db['firewall.wgtunnel.device'], 'wgtunnel')
        self.assertEqual(db['firewall.lan_wgtunnel.src'], 'lan')
        self.assertEqual(db['firewall.lan_wgtunnel.dest'], 'wgtunnel')
        self.assertEqual(db['firewall.wifi_wgtunnel.position'], 'ruleset-append')
        self.assertIn('ubus call network reload', self.r.calls())
        self.assertIn('ifup wgtunnel', self.r.calls())

        # 尚未选中任何 SSID：inet 与 bridge 均未激活规则，允许用户先测试隧道再切 Wi-Fi
        self.assertNotIn('wifi_wgtunnel_dns_dnat', self.r.inet_nft.read_text(encoding='utf-8'))
        self.assertNotIn('table bridge wifi_wgtunnel {', self.r.bridge_nft.read_text(encoding='utf-8'))

        # 开启 SSID "91" 走加密隧道
        self.r.reset_calls()
        res = self.r.run('set', '91', '1')
        self.assertEqual(res.returncode, 0, res.stderr.decode())
        br = self.r.bridge_nft.read_text(encoding='utf-8')
        self.assertIn('table bridge wifi_wgtunnel {', br)
        self.assertIn('iifname { "phy1-ap0" } meta mark set meta mark | 0x10000000 counter', br)
        self.assertNotIn('phy1-ap1', br)
        self.assertNotIn('phy1-sta0', br)
        self.assertNotIn('lan1', br)

        inet = self.r.inet_nft.read_text(encoding='utf-8')
        self.assertIn('chain wifi_wgtunnel_dns_dnat', inet)
        self.assertIn('priority dstnat + 2', inet)
        self.assertIn('meta mark & 0x50000000 == 0x10000000 udp dport 53 counter dnat ip to 119.29.29.29:53', inet)
        self.assertIn('meta mark & 0x50000000 == 0x10000000 tcp dport 53 counter dnat ip to 119.29.29.29:53', inet)
        self.assertIn('chain wifi_wgtunnel_killswitch', inet)
        self.assertIn('priority filter - 19', inet)
        self.assertIn('oifname != "br-lan" oifname != "wgtunnel" counter reject', inet)
        self.assertIn('oifname "wgtunnel" counter comment "wifi-wgtunnel: count tunneled Wi-Fi egress"', inet)
        self.assertIn('chain wifi_wgtunnel_proxy_input', inet)
        self.assertIn('fw4 -q reload', self.r.calls())

        # 幂等性：重复 apply 不再重载网络或防火墙
        self.r.reset_calls()
        self.assertEqual(self.r.run('apply').returncode, 0)
        self.assertNotIn('fw4 -q reload', self.r.calls())
        self.assertNotIn('ubus call network reload', self.r.calls())

    def test_clear_preshared_key_and_killswitch_toggle(self):
        self.assertEqual(self._configure_valid(killswitch='1', psk=PSK_KEY).returncode, 0)
        self.assertEqual(self.r.run('set', '91', '1').returncode, 0)
        res = self.r.run('configure', 'clear_preshared_key=1', 'killswitch=0')
        self.assertEqual(res.returncode, 0, res.stderr.decode())
        db = self.r.uci()
        self.assertEqual(db.get('wifi-wgtunnel.main.preshared_key', ''), '')
        self.assertNotIn('network.wgtunnel_peer.preshared_key', db)
        inet = self.r.inet_nft.read_text(encoding='utf-8')
        self.assertNotIn('kill-switch block WAN leak', inet)
        self.assertIn('block Wi-Fi IPv6 bypass', inet)
        self.assertIn('count tunneled Wi-Fi egress', inet)

    def test_disable_cleans_uci_rules_and_prunes_stale_fw4_chains(self):
        self.assertEqual(self._configure_valid().returncode, 0)
        self.assertEqual(self.r.run('set', '91', '1').returncode, 0)
        (self.r.dir / 'nft_fw4_out').write_text(
            'table inet fw4 {\n'
            '\tchain wifi_wgtunnel_dns_dnat {\n\t}\n'
            '\tchain wifi_wgtunnel_killswitch {\n\t}\n'
            '\tchain wifi_wgtunnel_proxy_input {\n\t}\n'
            '}\n',
            encoding='utf-8',
            newline='\n',
        )
        self.r.reset_calls()
        res = self.r.run('configure', 'enabled=0')
        self.assertEqual(res.returncode, 0, res.stderr.decode())
        db = self.r.uci()
        self.assertNotIn('network.wgtunnel', db)
        self.assertNotIn('network.wgtunnel_mark', db)
        self.assertNotIn('firewall.wgtunnel', db)
        self.assertNotIn('firewall.lan_wgtunnel', db)
        self.assertNotIn('table bridge wifi_wgtunnel {', self.r.bridge_nft.read_text(encoding='utf-8'))
        self.assertNotIn('wifi_wgtunnel_dns_dnat', self.r.inet_nft.read_text(encoding='utf-8'))
        calls = self.r.calls()
        self.assertIn('ifdown wgtunnel', calls)
        self.assertIn('nft delete chain inet fw4 wifi_wgtunnel_dns_dnat', calls)
        self.assertIn('nft delete chain inet fw4 wifi_wgtunnel_killswitch', calls)
        self.assertIn('nft delete chain inet fw4 wifi_wgtunnel_proxy_input', calls)

    def test_status_reports_wg_stats_counters_and_lanonly_conflict(self):
        self.assertEqual(self._configure_valid().returncode, 0)
        self.assertEqual(self.r.run('set', '91', '1').returncode, 0)
        self.r.lanonly_list.write_text('91\n', encoding='utf-8', newline='\n')
        (self.r.dir / 'bridge_active').write_text('1', encoding='utf-8')
        (self.r.dir / 'wg_dump').write_text(
            f'{PRIV_KEY}\t{PUB_KEY}\t51820\toff\n'
            f'{PEER_KEY}\t(none)\t1.2.3.4:51820\t0.0.0.0/0\t1700000000\t123456\t654321\t25\n',
            encoding='utf-8',
            newline='\n',
        )
        (self.r.dir / 'nft_fw4_out').write_text(
            'table inet fw4 {\n'
            '\tchain wifi_wgtunnel_dns_dnat {\n'
            '\t\tiifname "br-lan" udp dport 53 counter packets 37 bytes 2400 dnat ip to 119.29.29.29:53\n'
            '\t\tiifname "br-lan" tcp dport 53 counter packets 3 bytes 180 dnat ip to 119.29.29.29:53\n'
            '\t}\n'
            '\tchain wifi_wgtunnel_killswitch {\n'
            '\t\tmeta mark & 0x10000000 != 0 oifname != "br-lan" oifname != "wgtunnel" counter packets 5 bytes 300 reject\n'
            '\t\tmeta mark & 0x10000000 != 0 oifname "wgtunnel" counter packets 999 bytes 888000 comment "wifi-wgtunnel: count tunneled Wi-Fi egress"\n'
            '\t}\n'
            '}\n',
            encoding='utf-8',
            newline='\n',
        )
        res = self.r.run('status', extra_env={'FAKE_NOW': '1700000042'})
        self.assertEqual(res.returncode, 0, res.stderr.decode())
        st = json.loads(res.stdout.decode('utf-8'))
        rt = st['runtime']
        self.assertTrue(rt['wg_installed'])
        self.assertTrue(rt['config_ready'])
        self.assertTrue(rt['iface_up'])
        self.assertTrue(rt['bridge_active'])
        self.assertEqual(rt['endpoint'], '1.2.3.4:51820')
        self.assertEqual(rt['handshake_age'], 42)
        self.assertEqual(rt['rx_bytes'], 123456)
        self.assertEqual(rt['tx_bytes'], 654321)
        self.assertEqual(rt['dns_dnat_packets'], 40)
        self.assertEqual(rt['tunneled_packets'], 999)
        self.assertEqual(rt['killswitch_blocked'], 5)
        s91 = next(s for s in st['ssids'] if s['ssid'] == '91')
        self.assertTrue(s91['tunneled'])
        self.assertTrue(s91['lanonly'])
        self.assertEqual(s91['stations'], 2)

    def test_not_ready_wifi_preserves_bridge_and_nft_fail_safe(self):
        self.assertEqual(self._configure_valid().returncode, 0)
        self.assertEqual(self.r.run('set', '91', '1').returncode, 0)
        before_br = self.r.bridge_nft.read_text(encoding='utf-8')
        self.r.add_iface('phy1-ap0', None)
        res = self.r.run('apply')
        self.assertEqual(res.returncode, 2)
        self.assertEqual(self.r.bridge_nft.read_text(encoding='utf-8'), before_br)

        self.r.add_iface('phy1-ap0', '91')
        (self.r.dir / 'nft_fail_bridge').write_text('1', encoding='utf-8')
        self.assertEqual(self.r.run('set', 'CampusGuest', '1').returncode, 3)
        self.assertIn('校验失败', self.r.bridge_nft.read_text(encoding='utf-8'))
        self.assertNotIn('table bridge wifi_wgtunnel {', self.r.bridge_nft.read_text(encoding='utf-8'))

    def test_connectivity_test_and_refresh_endpoint(self):
        self.assertEqual(self._configure_valid(host='wg.example.com').returncode, 0)
        # 尚未握手且 ping 失败 -> 给出明确未握手提示
        res = self.r.run('test', extra_env={'FAKE_NOW': '1700000100'})
        self.assertEqual(res.returncode, 0)
        t1 = json.loads(res.stdout.decode('utf-8'))
        self.assertFalse(t1['ok'])
        self.assertIn('尚未完成 WireGuard 握手', t1['error'])

        # 握手正常且 ping 通 -> 返回 RTT
        (self.r.dir / 'wg_dump').write_text(
            f'{PRIV_KEY}\t{PUB_KEY}\t51820\toff\n'
            f'{PEER_KEY}\t(none)\t1.2.3.4:51820\t0.0.0.0/0\t1700000090\t500\t400\t25\n',
            encoding='utf-8',
            newline='\n',
        )
        (self.r.dir / 'ping_ok').write_text('1', encoding='utf-8')
        res = self.r.run('test', extra_env={'FAKE_NOW': '1700000100'})
        t2 = json.loads(res.stdout.decode('utf-8'))
        self.assertTrue(t2['ok'])
        self.assertEqual(t2['rtt_ms'], '24.8')
        self.assertEqual(t2['handshake_age'], 10)

        # refresh-endpoint：握手新鲜时不触发 ifup，握手超过 180 秒时触发 ifup
        self.r.reset_calls()
        self.assertEqual(self.r.run('refresh-endpoint', extra_env={'FAKE_NOW': '1700000150'}).returncode, 0)
        self.assertNotIn('ifup wgtunnel', self.r.calls())
        self.assertEqual(self.r.run('refresh-endpoint', extra_env={'FAKE_NOW': '1700000500'}).returncode, 0)
        self.assertIn('ifup wgtunnel', self.r.calls())

        # 纯 IPv4 端点不触发 refresh-endpoint
        self.assertEqual(self.r.run('configure', 'endpoint_host=1.2.3.4').returncode, 0)
        self.r.reset_calls()
        self.assertEqual(self.r.run('refresh-endpoint', extra_env={'FAKE_NOW': '1700000900'}).returncode, 0)
        self.assertNotIn('ifup wgtunnel', self.r.calls())


class FileAndWorkflowTests(unittest.TestCase):
    def test_files_lf_utf8_and_shell_syntax(self):
        sh = shell()
        text_files = [
            CTL, CFG, LIST_FILE, BRIDGE_NFT, INET_NFT,
            NET_HOTPLUG, IFACE_HOTPLUG, DEFAULTS, FW4GUARD, BANNER,
            VIEW, MENU, ACL, DOC,
        ]
        for p in text_files:
            raw = p.read_bytes()
            self.assertNotIn(b'\r\n', raw, f'{p.name} 必须为 LF 换行')
            raw.decode('utf-8')
        if sh:
            for p in [CTL, NET_HOTPLUG, IFACE_HOTPLUG, DEFAULTS, FW4GUARD, BANNER]:
                res = subprocess.run(sh + ['-n', p.as_posix()], capture_output=True)
                self.assertEqual(res.returncode, 0, f'{p.name} 语法错：{res.stderr.decode()}')

    def test_luci_json_and_js_hygiene(self):
        menu = json.loads(MENU.read_text(encoding='utf-8'))
        self.assertIn('admin/network/wifi-wgtunnel', menu)
        self.assertEqual(menu['admin/network/wifi-wgtunnel']['action']['path'], 'wifi-wgtunnel-v1')

        acl = json.loads(ACL.read_text(encoding='utf-8'))
        entry = acl['luci-app-wifi-wgtunnel']
        self.assertIn('/usr/libexec/wifi-wgtunnel/ctl status', entry['read']['file'])
        for cmd in ['genkey', 'apply', 'test', 'set *', 'configure *']:
            self.assertIn(f'/usr/libexec/wifi-wgtunnel/ctl {cmd}', entry['write']['file'])

        js = VIEW.read_text(encoding='utf-8')
        self.assertNotIn('innerHTML', js, 'LuCI 视图应全程使用 E()，禁止 innerHTML')
        if shutil.which('node'):
            res = subprocess.run(['node', '--check', VIEW.as_posix()], capture_output=True)
            self.assertEqual(res.returncode, 0, res.stderr.decode())

    def test_fw4guard_and_workflow_integration(self):
        guard = FW4GUARD.read_text(encoding='utf-8')
        self.assertIn('/etc/wifi-wgtunnel.nft', guard)

        wf = WORKFLOW.read_text(encoding='utf-8')
        for token in [
            'kmod-wireguard', 'wireguard-tools', 'ip-tiny',
            'chmod 0600 ib/files/etc/config/wifi-wgtunnel',
            'tests/test_wifi_wgtunnel.py',
            'tests/test_wifi_wgtunnel_web.cjs',
            'check-wgtunnel-combined.nft',
        ]:
            self.assertIn(token, wf, f'build.yml 缺少 {token}')


def render_for_ci(bridge_path, inet_path):
    sh = shell()
    if not sh:
        sys.exit('需要 busybox ash 或 dash')
    with tempfile.TemporaryDirectory(prefix='wifi-wgtunnel-ci-') as temp:
        r = FakeRouter(sh, temp)
        if bridge_path:
            res = r.run('render-bridge', '--sample')
            if res.returncode != 0:
                sys.exit(res.stderr.decode('utf-8'))
            Path(bridge_path).write_bytes(res.stdout)
        if inet_path:
            res = r.run('render-inet', '--force')
            if res.returncode != 0:
                sys.exit(res.stderr.decode('utf-8'))
            Path(inet_path).write_bytes(res.stdout)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument('--render-bridge')
    parser.add_argument('--render-inet')
    known, rest = parser.parse_known_args()
    if known.render_bridge or known.render_inet:
        render_for_ci(known.render_bridge, known.render_inet)
        sys.exit(0)
    unittest.main(argv=[sys.argv[0], *rest])
