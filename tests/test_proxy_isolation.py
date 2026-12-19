"""Linux-only integration test. Run under unshare --net with rendered rules."""
from pathlib import Path
import socket
import subprocess
import sys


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


if __name__ == '__main__':
    if sys.argv[1] == '--client':
        client()
    else:
        run(sys.argv[1])
