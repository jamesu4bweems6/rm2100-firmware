//go:build linux

package main

import (
	"encoding/binary"
	"fmt"
	"net"
	"os"
	"os/signal"
	"syscall"
	"unsafe"
)

const soOriginalDst = 80

func getOriginalDst(c *net.TCPConn) (net.IP, int, error) {
	sc, err := c.SyscallConn()
	if err != nil {
		return nil, 0, err
	}
	var sa struct {
		Family uint16
		Port   [2]byte
		Addr   [4]byte
		Zero   [8]byte
	}
	var serr error
	cerr := sc.Control(func(fd uintptr) {
		l := uint32(unsafe.Sizeof(sa))
		_, _, e := syscall.Syscall6(
			syscall.SYS_GETSOCKOPT,
			fd,
			syscall.SOL_IP,
			soOriginalDst,
			uintptr(unsafe.Pointer(&sa)),
			uintptr(unsafe.Pointer(&l)),
			0,
		)
		if e != 0 {
			serr = e
		}
	})
	if cerr != nil {
		return nil, 0, cerr
	}
	if serr != nil {
		return nil, 0, serr
	}
	port := int(binary.BigEndian.Uint16(sa.Port[:]))
	if sa.Family != syscall.AF_INET || port == 0 {
		return nil, 0, fmt.Errorf("invalid origdst family=%d port=%d", sa.Family, port)
	}
	return net.IPv4(sa.Addr[0], sa.Addr[1], sa.Addr[2], sa.Addr[3]), port, nil
}

func makeDialControl(mark int) func(string, string, syscall.RawConn) error {
	if mark == 0 {
		return nil
	}
	return func(network, address string, c syscall.RawConn) error {
		var serr error
		if err := c.Control(func(fd uintptr) {
			serr = syscall.SetsockoptInt(int(fd), syscall.SOL_SOCKET, syscall.SO_MARK, mark)
		}); err != nil {
			return err
		}
		return serr
	}
}

func notifyFlushSignal(ch chan<- os.Signal) {
	signal.Notify(ch, syscall.SIGUSR1)
}
