package main

import (
	"context"
	"net"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

// Query the local proxy directly. Do not accept answers from /etc/hosts or
// send probes through dnsmasq, whose upstreams are what we're deciding.
func probeDNS(ctx context.Context, port string) bool {
	var queried atomic.Bool
	r := net.Resolver{
		PreferGo: true,
		Dial: func(ctx context.Context, network, _ string) (net.Conn, error) {
			queried.Store(true)
			return (&net.Dialer{}).DialContext(ctx, network, net.JoinHostPort("127.0.0.1", port))
		},
	}
	ips, err := r.LookupIP(ctx, "ip4", "example.com.")
	return queried.Load() && err == nil && len(ips) != 0
}

// Both providers share one time budget. Keep output order stable so a
// difference in latency never causes a needless dnsmasq restart.
func healthyDNSPorts(ports string, timeout time.Duration) []string {
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	list := strings.Split(ports, ",")
	if len(list) > 2 {
		return nil
	}
	ok := make([]bool, len(list))
	var wg sync.WaitGroup
	for i, port := range list {
		wg.Add(1)
		go func() {
			defer wg.Done()
			ok[i] = probeDNS(ctx, port)
		}()
	}
	wg.Wait()
	var healthy []string
	for i, port := range list {
		if ok[i] {
			healthy = append(healthy, port)
		}
	}
	return healthy
}
