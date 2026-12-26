package main

import (
	"crypto/hmac"
	"crypto/sha1"
	"encoding/binary"
	"net/netip"
	"strings"
	"testing"
	"time"
)

// check builds a connection check the way a browser does.
func check(user, pwd string) []byte {
	pad := (len(user) + 3) &^ 3
	p := make([]byte, 24+pad, 200)
	p[1] = 1
	binary.BigEndian.PutUint16(p[2:], uint16(4+pad+24))
	binary.BigEndian.PutUint32(p[4:], 0x2112A442)
	binary.BigEndian.PutUint16(p[20:], 6)
	binary.BigEndian.PutUint16(p[22:], uint16(len(user)))
	copy(p[24:], user)
	mac := hmac.New(sha1.New, []byte(pwd))
	mac.Write(p)
	p = append(append(p, 0, 8, 0, 20), mac.Sum(nil)...)
	p = append(p, 0x80, 0x28, 0, 4, 1, 2, 3, 4) // FINGERPRINT follows in real ones
	binary.BigEndian.PutUint16(p[2:], uint16(len(p)-20))
	return p
}

func TestStunUfrag(t *testing.T) {
	if u, ok := stunUfrag(check("Srv1:brow", "pw")); !ok || u != "Srv1" {
		t.Fatalf("got %q %v", u, ok)
	}
	good := check("Srv1:brow", "pw")
	for n := range good { // a cut or damaged packet must not panic
		stunUfrag(good[:n])
		bad := append([]byte(nil), good...)
		bad[n] ^= 0xff
		stunUfrag(bad)
		stunSigned(good[:n], "pw")
		if n < len(good)-8 && stunSigned(bad, "pw") && n != 2 && n != 3 {
			t.Errorf("byte %d is not covered", n)
		}
	}
}

const sdp = "m=video 47336 UDP/TLS/RTP/SAVPF 116\r\nc=IN IP4 10.0.0.5\r\na=ice-ufrag:abcd\r\na=ice-pwd:secret\r\n" +
	"a=candidate:1 1 udp 2122260223 10.0.0.5 47336 typ host generation 0\r\na=end-of-candidates\r\n"

func TestRewrite(t *testing.T) {
	for host, want := range map[string]string{
		"127.0.0.1:8123": "127.0.0.1 8123",
		"localhost:8123": "127.0.0.1 8123",
		"192.168.1.9":    "192.168.1.9 7443",
		"[fd00::1]:9000": "fd00::1 9000",
	} {
		r := &relay{routes: routes{m: map[string]*route{}}, port: 7443}
		out, err := r.rewrite(sdp, host)
		if err != nil {
			t.Fatal(err)
		}
		if !strings.Contains(out, " udp 2130706431 "+want+" typ host") || !strings.Contains(out, " tcp 1518280447 "+want+" typ host tcptype passive") {
			t.Errorf("%s: %s", host, out)
		}
		if v, err := r.routes.open(check("abcd:brow", "secret")); err != nil || v.addr != netip.MustParseAddrPort("10.0.0.5:47336") {
			t.Errorf("route %v %v", v, err)
		}
	}
}

func TestLoopbackIsPerClient(t *testing.T) {
	a, b := loopback("192.168.1.2:1000"), loopback("192.168.1.3:1000")
	if a.Equal(b) || !a.Equal(loopback("192.168.1.2:2000")) || !a.IsLoopback() {
		t.Fatal(a, b)
	}
}

func TestRouteNeedsTheSessionsPassword(t *testing.T) {
	r := &routes{m: map[string]*route{}}
	r.add("Srv1", "right", netip.MustParseAddrPort("10.0.0.5:1"))
	unsigned := check("Srv1:brow", "right")[:32+4]
	binary.BigEndian.PutUint16(unsigned[2:], 16)
	for name, p := range map[string][]byte{
		"wrong password": check("Srv1:brow", "wrong"), "no signature": unsigned, "other session": check("Srv2:brow", "right"),
	} {
		if _, err := r.open(p); err == nil {
			t.Errorf("%s was accepted", name)
		}
	}
	if _, err := r.open(check("Srv1:brow", "right")); err != nil {
		t.Error(err)
	}
}

func TestRouteExpires(t *testing.T) {
	r := &routes{m: map[string]*route{}}
	r.add("Srv1", "pw", netip.MustParseAddrPort("10.0.0.5:1"))
	good := check("Srv1:brow", "pw")
	v, err := r.open(good)
	if err != nil {
		t.Fatal(err)
	}
	v.used = time.Now().Add(-2 * routeLife)
	if _, err := r.open(good); err != nil {
		t.Error("a session in use must not expire:", err)
	}
	r.close(v)
	r.close(v)
	v.used = time.Now().Add(-2 * routeLife)
	for range 2 { // the first try must not bring it back
		if _, err := r.open(good); err == nil {
			t.Error("an expired session was accepted")
		}
	}
}
