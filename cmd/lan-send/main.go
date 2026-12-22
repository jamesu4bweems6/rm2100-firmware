// LocalSend v2 bridge. Only metadata is retained on the router.
package main

import (
	"bytes"
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/sha256"
	"crypto/tls"
	"crypto/x509"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"log"
	"math/big"
	"net"
	"net/http"
	"os"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

const api = "/api/localsend/v2/"
const nativePort = 53317
const group = "224.0.0.167:53317"

type device struct {
	Alias       string `json:"alias"`
	Version     string `json:"version"`
	Fingerprint string `json:"fingerprint"`
	Protocol    string `json:"protocol"`
	Port        int    `json:"port"`
	DeviceType  string `json:"deviceType"`
	Announce    bool   `json:"announce,omitempty"`
}
type peer struct {
	device
	IP   string `json:"ip"`
	seen time.Time
}
type bridge struct {
	sync.Mutex
	self             device
	cert             tls.Certificate
	ip, origin, root string
	lan              *net.IPNet
	peers            map[string]peer
	pages            map[string]time.Time
	receiver         string
	sessions         map[string]*session
}

func token() string {
	var b [16]byte
	if _, err := rand.Read(b[:]); err != nil {
		panic(err)
	}
	return hex.EncodeToString(b[:])
}
func fingerprint(der []byte) string { return fmt.Sprintf("%X", sha256.Sum256(der)) }
func certificate() tls.Certificate {
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		log.Fatal(err)
	}
	tpl := &x509.Certificate{SerialNumber: big.NewInt(time.Now().UnixNano()), NotBefore: time.Now().Add(-time.Hour), NotAfter: time.Now().AddDate(1, 0, 0), KeyUsage: x509.KeyUsageDigitalSignature}
	der, err := x509.CreateCertificate(rand.Reader, tpl, tpl, &key.PublicKey, key)
	if err != nil {
		log.Fatal(err)
	}
	return tls.Certificate{Certificate: [][]byte{der}, PrivateKey: key}
}
func (b *bridge) remember(ip string, d device) (peer, bool) {
	if ip == b.ip || !b.lan.Contains(net.ParseIP(ip)) || d.Port != nativePort || d.Protocol != "https" || len(d.Alias) == 0 || len(d.Alias) > 128 || !strings.HasPrefix(d.Version, "2.") {
		return peer{}, false
	}
	d.Fingerprint = strings.ToUpper(strings.ReplaceAll(d.Fingerprint, ":", ""))
	if _, err := hex.DecodeString(d.Fingerprint); err != nil || len(d.Fingerprint) != 64 || d.Fingerprint == b.self.Fingerprint {
		return peer{}, false
	}
	b.Lock()
	defer b.Unlock()
	id := strings.ToLower(fingerprint([]byte(ip + d.Fingerprint))[:32])
	if _, ok := b.peers[id]; ok || len(b.peers) < 64 {
		b.peers[id] = peer{d, ip, time.Now()}
		return b.peers[id], true
	}
	return peer{}, false
}

// New clients expect the multicast announcement to be answered over HTTPS.
func (b *bridge) register(p peer) {
	var s session
	s.setup(p, b.cert)
	defer s.remote.CloseIdleConnections()
	data, _ := json.Marshal(b.self)
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	if resp, err := s.request(ctx, "register", bytes.NewReader(data), int64(len(data))); err == nil {
		resp.Body.Close()
	}
}
func (b *bridge) discover(iface *net.Interface) {
	addr, _ := net.ResolveUDPAddr("udp4", group)
	conn, err := net.ListenMulticastUDP("udp4", iface, addr)
	if err != nil {
		log.Print(err)
		return
	}
	defer conn.Close()
	out, err := net.DialUDP("udp4", &net.UDPAddr{IP: net.ParseIP(b.ip)}, addr)
	if err != nil {
		log.Print(err)
		return
	}
	defer out.Close()
	announce := func() {
		d := b.self
		d.Announce = true
		data, _ := json.Marshal(d)
		out.Write(data)
	}
	buf := make([]byte, 4096)
	var next, last time.Time
	for {
		if time.Now().After(next) {
			announce()
			next = time.Now().Add(30 * time.Second)
		}
		conn.SetReadDeadline(next)
		n, src, err := conn.ReadFromUDP(buf)
		if err != nil {
			if e, ok := err.(net.Error); ok && e.Timeout() {
				continue
			}
			return
		}
		var d device
		if src.IP.String() != b.ip && b.lan.Contains(src.IP) && json.Unmarshal(buf[:n], &d) == nil {
			p, ok := b.remember(src.IP.String(), d)
			if ok && (d.Announce || d.Version == "2.2") && time.Since(last) > time.Second {
				go b.register(p)
				last = time.Now()
			}
		}
	}
}

func (b *bridge) cleanup() {
	for range time.Tick(5 * time.Second) {
		b.Lock()
		for id, p := range b.peers {
			if time.Since(p.seen) > 95*time.Second {
				delete(b.peers, id)
			}
		}
		for id, t := range b.pages {
			if time.Since(t) > 25*time.Second {
				delete(b.pages, id)
				if b.receiver == id {
					b.receiver = ""
				}
			}
		}
		for id, s := range b.sessions {
			if time.Since(s.last) > 150*time.Second || s.ctx.Err() != nil {
				s.stop()
				delete(b.sessions, id)
			}
		}
		b.Unlock()
	}
}
func serve(addr string, cert *tls.Certificate, h http.HandlerFunc) error {
	l, err := net.Listen("tcp4", addr)
	if err != nil {
		return err
	}
	if cert != nil {
		l = tls.NewListener(l, &tls.Config{Certificates: []tls.Certificate{*cert}, MinVersion: tls.VersionTLS12, ClientAuth: tls.RequestClientCert})
	}
	// Cap accepted sockets before the TLS handshake on memory-constrained routers.
	var active atomic.Int32
	srv := http.Server{ConnState: func(c net.Conn, state http.ConnState) {
		switch state {
		case http.StateNew:
			if active.Add(1) > 48 {
				c.Close()
			}
		case http.StateClosed:
			active.Add(-1)
		}
	}, Handler: h, ReadHeaderTimeout: 5 * time.Second, IdleTimeout: 20 * time.Second, MaxHeaderBytes: 8192}
	return srv.Serve(l)
}
func main() {
	if len(os.Args) != 3 {
		log.Fatal("usage: lan-send LAN_IP WEB_PORT")
	}
	ip := os.Args[1]
	cert := certificate()
	b := &bridge{cert: cert, ip: ip, origin: "http://" + ip + ":" + os.Args[2], root: "/tmp/lan-transfer/peers/", self: device{"邻传 OpenWrt", "2.0", fingerprint(cert.Certificate[0]), "https", nativePort, "server", false}, peers: map[string]peer{}, pages: map[string]time.Time{}, sessions: map[string]*session{}}
	if root := os.Getenv("LAN_SEND_PEERS"); root != "" {
		b.root = root + "/"
	}
	ifaces, _ := net.Interfaces()
	for _, i := range ifaces {
		addrs, _ := i.Addrs()
		for _, a := range addrs {
			host, network, err := net.ParseCIDR(a.String())
			if err == nil && host.String() == ip && host.To4() != nil && !host.IsUnspecified() {
				b.lan = network
				go b.cleanup()
				go b.discover(&i)
				go func() { log.Fatal(serve(ip+":53317", &cert, b.native)) }()
				log.Fatal(serve(ip+":53318", nil, b.web))
			}
		}
	}
	log.Fatal("no LAN interface")
}

func newSession(owner, target string, o offer) *session {
	ctx, stop := context.WithCancel(context.Background())
	return &session{owner: owner, target: target, offer: o, ctx: ctx, stop: stop, last: time.Now(), ready: make(chan struct{}), received: make(chan struct{}), streams: make(chan *stream), tokens: map[string]string{}}
}
