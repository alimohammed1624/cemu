package main

import (
	"encoding/binary"
	"net/netip"
	"strings"
	"testing"
)

func check(user string) []byte {
	pad := (len(user) + 3) &^ 3
	p := make([]byte, 24+pad)
	p[1] = 1
	binary.BigEndian.PutUint16(p[2:], uint16(4+pad))
	binary.BigEndian.PutUint32(p[4:], 0x2112A442)
	binary.BigEndian.PutUint16(p[20:], 6)
	binary.BigEndian.PutUint16(p[22:], uint16(len(user)))
	copy(p[24:], user)
	return p
}

func TestStunUfrag(t *testing.T) {
	if u, ok := stunUfrag(check("Srv1:brow")); !ok || u != "Srv1" {
		t.Fatalf("got %q %v", u, ok)
	}
	good := check("Srv1:brow")
	for n := range good { // a cut or damaged packet must not panic
		stunUfrag(good[:n])
		bad := append([]byte(nil), good...)
		bad[n] ^= 0xff
		stunUfrag(bad)
	}
}

const sdp = "m=video 47336 UDP/TLS/RTP/SAVPF 116\r\nc=IN IP4 10.0.0.5\r\na=ice-ufrag:abcd\r\n" +
	"a=candidate:1 1 udp 2122260223 10.0.0.5 47336 typ host generation 0\r\na=end-of-candidates\r\n"

func TestRewrite(t *testing.T) {
	for host, want := range map[string]string{
		"127.0.0.1:8123": "127.0.0.1 8123",
		"localhost:8123": "127.0.0.1 8123",
		"192.168.1.9":    "192.168.1.9 7443",
		"[fd00::1]:9000": "fd00::1 9000",
	} {
		r := &relay{routes: routes{m: map[string]route{}}, port: 7443}
		out, err := r.rewrite(sdp, host)
		if err != nil {
			t.Fatal(err)
		}
		if !strings.Contains(out, " udp 2130706431 "+want+" typ host") || !strings.Contains(out, " tcp 1518280447 "+want+" typ host tcptype passive") {
			t.Errorf("%s: %s", host, out)
		}
		if a, ok := r.routes.find("abcd"); !ok || a != netip.MustParseAddrPort("10.0.0.5:47336") {
			t.Errorf("route %v %v", a, ok)
		}
	}
}

func TestLoopbackIsPerClient(t *testing.T) {
	a, b := loopback("192.168.1.2:1000"), loopback("192.168.1.3:1000")
	if a.Equal(b) || !a.Equal(loopback("192.168.1.2:2000")) || !a.IsLoopback() {
		t.Fatal(a, b)
	}
}
