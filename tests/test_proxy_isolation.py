"""Linux-only integration test. Run under unshare --net with rendered rules."""
from pathlib import Path
import socket
import subprocess
import sys
import time


def ip(*args):
    subprocess.run(['ip', *args], check=True)


def nft(rules):
    subprocess.run(['nft', '-f', '-'], input=rules, text=True, check=True)


def client():
    print('ready', flush=True)
    input()
    ip('addr', 'add', '192.168.77.2/24', 'dev', 'client0')
    ip('link', 'set', 'client0', 'up')
    ip('route', 'add', 'default', 'via', '192.168.77.1')
    # Both sockets terminate at the same local listener. Only the first
    # has been transparently redirected from an external destination.
    with socket.create_connection(('192.0.2.10', 80), 5) as proxy, \
            socket.create_connection(('192.168.77.1', 10880), 5) as local:
        proxy.sendall(b'p')
        local.sendall(b'l')
        input()
        local.sendall(b'y')
        proxy.sendall(b'x')
        try:
            proxy.recv(1)
        except ConnectionResetError:
            return
        raise AssertionError('the established proxy connection was not reset')


def run(rules):
    if Path('/proc/self/ns/net').samefile('/proc/1/ns/net') or socket.if_nameindex() != [(1, 'lo')]:
        raise RuntimeError('requires a fresh, isolated network namespace')
    wifi = Path(__file__).resolve().parents[1] / 'files/etc/nftables.d/40-wifi-lanonly.nft'
    nft('table inet fw4check {\n' + Path(rules).read_text() + '\n' + wifi.read_text() + '\n}\n')
    ip('link', 'add', 'br-lan', 'type', 'veth', 'peer', 'name', 'client0')
    ip('addr', 'add', '192.168.77.1/24', 'dev', 'br-lan')
    ip('link', 'set', 'br-lan', 'up')
    with socket.create_server(('0.0.0.0', 10880)) as listener, \
            subprocess.Popen(['unshare', '--net', sys.executable, __file__, '--client'],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as child:
        listener.settimeout(8)
        try:
            assert child.stdout.readline().strip() == 'ready'
            ip('link', 'set', 'client0', 'netns', str(child.pid))
            child.stdin.write('connect\n')
            child.stdin.flush()
            with listener.accept()[0] as proxy, listener.accept()[0] as local:
                proxy.settimeout(8)
                local.settimeout(8)
                assert proxy.recv(1) == b'p' and local.recv(1) == b'l'
                # Simulate the mark set by bridge prerouting when the user
                # switches this Wi-Fi network to LAN-only mid-connection.
                nft('table inet ingress_test {\nchain mark_wifi {\n'
                    'type filter hook prerouting priority raw; policy accept;\n'
                    'iifname "br-lan" meta mark set meta mark | 0x40000000\n}\n}\n')
                child.stdin.write('restricted\n')
                child.stdin.flush()
                assert local.recv(1) == b'y'
                assert child.wait(timeout=8) == 0
        finally:
            if child.poll() is None:
                child.kill()


def dns_client():
    print('ready', flush=True)
    input()
    ip('addr', 'add', '192.168.77.2/24', 'dev', 'client0')
    ip('link', 'set', 'client0', 'up')
    ip('route', 'add', 'default', 'via', '192.168.77.1')
    dst = ('192.0.2.53', 53)
    with socket.create_connection(dst, 5) as tcp, socket.socket(type=socket.SOCK_DGRAM) as udp:
        udp.settimeout(5)
        udp.connect(dst)
        tcp.sendall(b't')
        udp.send(b'u')
        assert tcp.recv(1) == b't' and udp.recv(1) == b'u'
        print('connected', flush=True)
        input()
        tcp.sendall(b'x')
        try:
            tcp.recv(1)
        except ConnectionResetError:
            pass
        else:
            raise AssertionError('旧 TCP DNS 连接未被重置')
        udp.send(b'x')
        # ICMP 限速可能丢掉拒绝通知，父进程直接核对 input 规则计数。
        # 新源端口建立新的 conntrack 项，必须命中隧道 DNS 的 DNAT。
        with socket.socket(type=socket.SOCK_DGRAM) as fresh:
            fresh.sendto(b'n', dst)
        print('sent', flush=True)
        input()  # 父进程读完计数后再销毁 veth 所在命名空间


def run_dns(campus_rules, tunnel_rules, bridge_rules):
    if Path('/proc/self/ns/net').samefile('/proc/1/ns/net') or socket.if_nameindex() != [(1, 'lo')]:
        raise RuntimeError('requires a fresh, isolated network namespace')
    nft('table inet fw4 {\n' + Path(campus_rules).read_text() +
        '\n' + Path(tunnel_rules).read_text() + '\n}\n' + Path(bridge_rules).read_text())
    # 使用内核实际输出核对集合顺序、计数器、DNAT 和标记的格式差异。
    ctl = Path(__file__).resolve().parents[1] / 'files/usr/libexec/wifi-wgtunnel/ctl'
    functions, sep, _ = ctl.read_text(encoding='utf-8').partition('\ncmd=$1\n')
    assert sep
    check = '''
        expected=$(cat "$1" "$2" | rule_inventory)
        [ -n "$expected" ] || exit 1
        ENABLED=0 NET_CHANGED=0 RUN_DIR=/nonexistent
        firewall_matches || exit 1
        nft delete table bridge wifi_wgtunnel || exit 1
        ! firewall_matches
    '''
    subprocess.run(['sh', '-s', '--', tunnel_rules, bridge_rules],
                   input=functions + check, text=True, check=True)
    ip('link', 'add', 'br-lan', 'type', 'veth', 'peer', 'name', 'client0')
    ip('addr', 'add', '192.168.77.1/24', 'dev', 'br-lan')
    ip('link', 'set', 'br-lan', 'up')
    with socket.create_server(('0.0.0.0', 53)) as listener, socket.socket(type=socket.SOCK_DGRAM) as udp, \
            subprocess.Popen(['unshare', '--net', sys.executable, __file__, '--dns-client'],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as child:
        listener.settimeout(8)
        udp.settimeout(8)
        udp.bind(('0.0.0.0', 53))
        try:
            assert child.stdout.readline().strip() == 'ready'
            ip('link', 'set', 'client0', 'netns', str(child.pid))
            child.stdin.write('connect\n')
            child.stdin.flush()
            with listener.accept()[0] as tcp:
                tcp.settimeout(8)
                assert tcp.recv(1) == b't'
                data, addr = udp.recvfrom(1)
                assert data == b'u'
                tcp.sendall(b't')
                udp.sendto(data, addr)
                assert child.stdout.readline().strip() == 'connected'
                # 模拟网桥开始打标。DNAT 后只计数并丢弃，不需要外网或 DNS 服务器。
                nft('''table inet test_dns {
                    chain mark_wifi {
                        type filter hook prerouting priority raw; policy accept;
                        iifname "br-lan" meta mark set meta mark | 0x10000000
                    }
                    chain after_dnat {
                        type filter hook prerouting priority dstnat + 9; policy accept;
                        ip daddr 223.5.5.5 udp dport 53 counter drop
                    }
                }''')
                child.stdin.write('switch\n')
                child.stdin.flush()
                assert child.stdout.readline().strip() == 'sent'
                for _ in range(20):
                    rules = subprocess.check_output(['nft', '-n', 'list', 'chain', 'inet', 'test_dns', 'after_dnat'],
                                                    text=True)
                    if 'counter packets 1 ' in rules:
                        break
                    time.sleep(0.05)
                assert 'counter packets 1 ' in rules, rules
                guard = subprocess.check_output(['nft', '-n', 'list', 'chain', 'inet', 'fw4',
                                                 'wifi_wgtunnel_proxy_input'], text=True)
                assert 'udp dport 53 counter packets 1 ' in guard, guard
                child.stdin.write('done\n')
                child.stdin.flush()
                assert child.wait(timeout=8) == 0
        finally:
            if child.poll() is None:
                child.kill()


if __name__ == '__main__':
    if sys.argv[1] == '--client':
        client()
    elif sys.argv[1] == '--dns-client':
        dns_client()
    elif sys.argv[1] == '--dns':
        run_dns(*sys.argv[2:])
    else:
        run(sys.argv[1])
