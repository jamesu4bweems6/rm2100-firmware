//go:build !linux

package main

import (
	"fmt"
	"net"
	"os"
	"syscall"
)

func getOriginalDst(c *net.TCPConn) (net.IP, int, error) {
	return nil, 0, fmt.Errorf("SO_ORIGINAL_DST requires linux")
}

func makeDialControl(mark int) func(string, string, syscall.RawConn) error {
	return nil
}

func notifyFlushSignal(ch chan<- os.Signal) {}
