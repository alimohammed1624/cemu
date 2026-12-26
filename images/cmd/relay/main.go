// cemu-relay puts a whole TailRemote session behind one published port.
//
// TailRemote answers a browser with the address of its own network interface
// and a random UDP port. Inside a container that address is private (Docker) or
// is the host's own address (rootless Podman), so the browser cannot reach it.
// The relay forwards the web page, replaces the address in the answer with the
// one the browser itself used, and carries the media over that same port: UDP
// when it is published, otherwise TCP (ICE-TCP, RFC 6544). Media stays
// encrypted end to end between TailRemote and the browser.
package main

import (
	"bufio"
	"bytes"
	"crypto/hmac"
	"crypto/sha1"
	"encoding/binary"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"hash/fnv"
	"io"
	"log"
	"net"
	"net/http"
	"net/http/httputil"
	"net/netip"
	"net/url"
	"os"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

const (
	maxPacket   = 65535
	maxAnswer   = 1 << 20
	maxSessions = 256
	idle        = 90 * time.Second
	routeLife   = 2 * time.Minute
)

// routes remembers which local UDP address belongs to which ICE name.
type routes struct {
	sync.Mutex
	m map[string]*route
}
type route struct {
	addr netip.AddrPort
	pwd  string    // the session's ice-pwd, from TailRemote's answer
	used time.Time // when it was made, or when its last browser left
	live int       // browsers connected through it
}

func (v *route) expired(now time.Time) bool { return v.live == 0 && now.Sub(v.used) > routeLife }

func (r *routes) add(ufrag, pwd string, a netip.AddrPort) {
	r.Lock()
	defer r.Unlock()
	now := time.Now()
	for k, v := range r.m {
		if v.expired(now) {
			delete(r.m, k)
		}
	}
	r.m[ufrag] = &route{addr: a, pwd: pwd, used: now}
}

// open returns the route that a connection check belongs to and marks it as in
// use. The check must be signed with that session's password, and the session
// must be new or still in use: TailRemote's port may belong to something else
// later.
func (r *routes) open(check []byte) (*route, error) {
	ufrag, ok := stunUfrag(check)
	if !ok {
		return nil, errors.New("not a connection check")
	}
	r.Lock()
	defer r.Unlock()
	v := r.m[ufrag]
	if v == nil {
		return nil, errors.New("unknown session")
	}
	if v.expired(time.Now()) {
		delete(r.m, ufrag)
		return nil, errors.New("expired session")
	}
	if !stunSigned(check, v.pwd) {
		return nil, errors.New("wrong signature")
	}
	v.live++
	return v, nil
}

func (r *routes) close(v *route) {
	r.Lock()
	defer r.Unlock()
	v.live--
	v.used = time.Now()
}

// stunAttr returns the position of an attribute's header and its value.
func stunAttr(p []byte, want uint16) (int, []byte) {
	if len(p) < 20 || p[0] != 0 || p[1] != 1 || binary.BigEndian.Uint32(p[4:]) != 0x2112A442 {
		return 0, nil
	}
	end := 20 + int(binary.BigEndian.Uint16(p[2:]))
	if end > len(p) {
		return 0, nil
	}
	for i := 20; i+4 <= end; {
		kind, n := binary.BigEndian.Uint16(p[i:]), int(binary.BigEndian.Uint16(p[i+2:]))
		if i+4+n > end {
			return 0, nil
		}
		if kind == want {
			return i, p[i+4 : i+4+n]
		}
		i += 4 + (n+3)&^3
	}
	return 0, nil
}

// stunSigned checks MESSAGE-INTEGRITY (RFC 8489, section 14.5).
func stunSigned(p []byte, pwd string) bool {
	at, sum := stunAttr(p, 0x0008)
	if len(sum) != sha1.Size || pwd == "" {
		return false
	}
	// The signed text ends before the attribute, with a length that includes it.
	head := append([]byte(nil), p[:at]...)
	binary.BigEndian.PutUint16(head[2:], uint16(at-20+24))
	mac := hmac.New(sha1.New, []byte(pwd))
	mac.Write(head)
	return hmac.Equal(mac.Sum(nil), sum)
}

// stunUfrag returns the server's ICE name from a STUN binding request.
func stunUfrag(p []byte) (string, bool) {
	_, user := stunAttr(p, 0x0006) // USERNAME is "<server>:<browser>"
	name, _, ok := strings.Cut(string(user), ":")
	return name, ok && name != ""
}

type relay struct {
	routes   routes
	sessions atomic.Int32
	port     int    // published port when the browser's address names none
	advert   string // file with "address port" for tailnet names
}

// upstream is one browser's own socket towards TailRemote.
type upstream struct {
	*net.UDPConn
	route *route
}

func (r *relay) dial(first []byte) (*upstream, error) {
	if r.sessions.Load() >= maxSessions {
		return nil, errors.New("too many sessions")
	}
	v, err := r.routes.open(first)
	if err != nil {
		return nil, err
	}
	c, err := net.DialUDP("udp", nil, net.UDPAddrFromAddrPort(v.addr))
	if err != nil {
		r.routes.close(v)
		return nil, err
	}
	_ = c.SetReadBuffer(4 << 20)
	r.sessions.Add(1)
	return &upstream{c, v}, nil
}

func (r *relay) hangup(c *upstream) {
	c.Close()
	r.routes.close(c.route)
	r.sessions.Add(-1)
}

// serveUDP carries media for browsers that reach the port over UDP.
func (r *relay) serveUDP(pc *net.UDPConn) error {
	_ = pc.SetReadBuffer(4 << 20)
	_ = pc.SetWriteBuffer(4 << 20)
	var mu sync.Mutex
	peers := map[netip.AddrPort]*upstream{}
	buf := make([]byte, maxPacket)
	for {
		n, from, err := pc.ReadFromUDPAddrPort(buf)
		if errors.Is(err, net.ErrClosed) {
			return err
		} else if err != nil {
			continue
		}
		mu.Lock()
		up := peers[from]
		mu.Unlock()
		if up == nil {
			if up, err = r.dial(buf[:n]); err != nil {
				continue
			}
			mu.Lock()
			peers[from] = up
			mu.Unlock()
			go func(up *upstream, from netip.AddrPort) {
				defer func() {
					mu.Lock()
					delete(peers, from)
					mu.Unlock()
					r.hangup(up)
				}()
				b := make([]byte, maxPacket)
				for {
					_ = up.SetReadDeadline(time.Now().Add(idle))
					n, err := up.Read(b)
					if err != nil {
						return
					}
					_, _ = pc.WriteToUDPAddrPort(b[:n], from)
				}
			}(up, from)
		}
		_, _ = up.Write(buf[:n])
	}
}

// serveTCP carries media framed as in RFC 4571: two length bytes, then a packet.
func (r *relay) serveTCP(c net.Conn, br *bufio.Reader) {
	defer c.Close()
	buf := make([]byte, maxPacket)
	read := func() (int, error) {
		_ = c.SetReadDeadline(time.Now().Add(idle))
		var h [2]byte
		if _, err := io.ReadFull(br, h[:]); err != nil {
			return 0, err
		}
		return io.ReadFull(br, buf[:binary.BigEndian.Uint16(h[:])])
	}
	n, err := read()
	if err != nil {
		return
	}
	up, err := r.dial(buf[:n])
	if err != nil {
		return
	}
	defer r.hangup(up)
	go func() {
		defer c.Close()
		b := make([]byte, 2+maxPacket)
		for {
			n, err := up.Read(b[2:])
			if err != nil {
				return
			}
			binary.BigEndian.PutUint16(b, uint16(n))
			_ = c.SetWriteDeadline(time.Now().Add(10 * time.Second))
			if _, err := c.Write(b[:2+n]); err != nil {
				return
			}
		}
	}()
	for err == nil {
		_, _ = up.Write(buf[:n])
		n, err = read()
	}
}

// split sorts new connections: a length prefix starts with a byte below 0x20,
// an HTTP method with a letter.
type split struct {
	net.Listener
	web   chan net.Conn
	media func(net.Conn, *bufio.Reader)
}
type peeked struct {
	net.Conn
	r *bufio.Reader
}

func (p peeked) Read(b []byte) (int, error) { return p.r.Read(b) }

func (s *split) run() error {
	for {
		c, err := s.Listener.Accept()
		if errors.Is(err, net.ErrClosed) {
			return err
		} else if err != nil {
			time.Sleep(50 * time.Millisecond)
			continue
		}
		go func() {
			br := bufio.NewReaderSize(c, 4096)
			_ = c.SetReadDeadline(time.Now().Add(15 * time.Second))
			b, err := br.Peek(1)
			if err != nil {
				c.Close()
				return
			}
			_ = c.SetReadDeadline(time.Time{})
			if b[0] < 0x20 {
				s.media(c, br)
			} else {
				s.web <- peeked{c, br}
			}
		}()
	}
}
func (s *split) Accept() (net.Conn, error) { return <-s.web, nil }

// reach works out the address and port at which the browser can reach us.
func (r *relay) reach(host string) (netip.Addr, int, error) {
	name, port := host, r.port
	if h, p, err := net.SplitHostPort(host); err == nil {
		name = h
		if n, err := strconv.Atoi(p); err == nil && n > 0 && n < 65536 {
			port = n
		}
	}
	name = strings.Trim(name, "[]")
	if strings.HasSuffix(name, ".ts.net") && r.advert != "" {
		// HTTPS arrives through "tailscale serve"; media goes to the machine itself.
		b, err := os.ReadFile(r.advert)
		if err != nil {
			return netip.Addr{}, 0, err
		}
		a, err := netip.ParseAddr(strings.TrimSpace(string(b)))
		return a, r.port, err
	}
	if name == "localhost" || strings.HasSuffix(name, ".localhost") {
		return netip.AddrFrom4([4]byte{127, 0, 0, 1}), port, nil
	}
	if a, err := netip.ParseAddr(name); err == nil {
		return a.WithZone(""), port, nil
	}
	ips, err := net.LookupIP(name)
	if err != nil || len(ips) == 0 {
		return netip.Addr{}, 0, fmt.Errorf("cannot resolve the host name used by the browser")
	}
	a, _ := netip.AddrFromSlice(ips[0])
	return a.Unmap(), port, nil
}

// rewrite puts our own address in front of the ones in an SDP answer.
func (r *relay) rewrite(sdp, host string) (string, error) {
	addr, port, err := r.reach(host)
	if err != nil {
		return sdp, err
	}
	var ufrag, pwd string
	var out []string
	for _, line := range strings.Split(sdp, "\r\n") {
		if v, ok := strings.CutPrefix(line, "a=ice-ufrag:"); ok {
			ufrag = v
		}
		if v, ok := strings.CutPrefix(line, "a=ice-pwd:"); ok {
			pwd = v
		}
		if v, ok := strings.CutPrefix(line, "a=candidate:"); ok {
			f := strings.Fields(v)
			if len(f) >= 8 && strings.EqualFold(f[2], "udp") && ufrag != "" {
				if a, err := netip.ParseAddrPort(net.JoinHostPort(f[4], f[5])); err == nil {
					r.routes.add(ufrag, pwd, a)
					out = append(out,
						fmt.Sprintf("a=candidate:81 1 udp 2130706431 %s %d typ host generation 0", addr, port),
						fmt.Sprintf("a=candidate:82 1 tcp 1518280447 %s %d typ host tcptype passive generation 0", addr, port))
					// Keep the original last: some browsers do not use 127.0.0.1.
					f[3] = "1000000000"
					line = "a=candidate:" + strings.Join(f, " ")
				}
			}
		}
		out = append(out, line)
	}
	return strings.Join(out, "\r\n"), nil
}

func (r *relay) answer(resp *http.Response) error {
	if !strings.HasSuffix(resp.Request.URL.Path, "/api/offer") || resp.StatusCode != 200 {
		return nil
	}
	body, err := io.ReadAll(io.LimitReader(resp.Body, maxAnswer))
	resp.Body.Close()
	if err != nil {
		return err
	}
	var m map[string]json.RawMessage
	var sdp string
	if json.Unmarshal(body, &m) == nil && json.Unmarshal(m["sdp"], &sdp) == nil {
		s, err := r.rewrite(sdp, resp.Request.Host)
		if err != nil {
			log.Printf("answer left unchanged: %v", err)
		}
		m["sdp"], _ = json.Marshal(s)
		body, _ = json.Marshal(m)
	}
	resp.Body = io.NopCloser(bytes.NewReader(body))
	resp.ContentLength = int64(len(body))
	resp.Header.Set("Content-Length", strconv.Itoa(len(body)))
	return nil
}

// loopback gives every client its own 127.x.y.z address, so that TailRemote's
// limit on wrong access codes locks out the guesser and nobody else.
func loopback(remote string) net.IP {
	h, _, _ := net.SplitHostPort(remote)
	f := fnv.New32a()
	_, _ = f.Write([]byte(h))
	s := f.Sum32()
	return net.IPv4(127, byte(1+s%254), byte(s>>8), byte(1+(s>>16)%254))
}

type roundTrip func(*http.Request) (*http.Response, error)

func (f roundTrip) RoundTrip(q *http.Request) (*http.Response, error) { return f(q) }

func main() {
	listen := flag.String("listen", ":7443", "address to listen on, TCP and UDP")
	to := flag.String("to", "http://127.0.0.1:7444", "TailRemote's direct listener")
	advert := flag.String("tailnet-address", "", "file with this machine's tailnet address")
	flag.Parse()
	log.SetFlags(0)
	log.SetPrefix("cemu-relay: ")

	target, err := url.Parse(*to)
	if err != nil {
		log.Fatal(err)
	}
	ln, err := net.Listen("tcp", *listen)
	if err != nil {
		log.Fatal(err)
	}
	port := ln.Addr().(*net.TCPAddr).Port
	pc, err := net.ListenUDP("udp", &net.UDPAddr{Port: port})
	if err != nil {
		log.Fatal(err)
	}
	r := &relay{routes: routes{m: map[string]*route{}}, port: port, advert: *advert}
	go func() { log.Fatal(r.serveUDP(pc)) }()

	// Connections are kept per client, because each client has its own source.
	var mu sync.Mutex
	transports := map[string]*http.Transport{}
	transport := func(remote string) *http.Transport {
		ip := loopback(remote)
		mu.Lock()
		defer mu.Unlock()
		t := transports[ip.String()]
		if t == nil {
			if len(transports) > maxSessions {
				for k, old := range transports {
					old.CloseIdleConnections()
					delete(transports, k)
				}
			}
			d := &net.Dialer{Timeout: 5 * time.Second, LocalAddr: &net.TCPAddr{IP: ip}}
			t = &http.Transport{DialContext: d.DialContext, IdleConnTimeout: idle, DisableCompression: true}
			transports[ip.String()] = t
		}
		return t
	}
	proxy := &httputil.ReverseProxy{
		FlushInterval: -1,
		Transport: roundTrip(func(q *http.Request) (*http.Response, error) {
			return transport(q.RemoteAddr).RoundTrip(q)
		}),
		ModifyResponse: r.answer,
		Rewrite: func(p *httputil.ProxyRequest) {
			p.SetURL(target)
			p.Out.Host = p.In.Host
			if strings.HasSuffix(p.In.URL.Path, "/api/offer") {
				p.Out.Header.Del("Accept-Encoding")
			}
		},
		ErrorHandler: func(w http.ResponseWriter, _ *http.Request, _ error) {
			w.Header().Set("Content-Type", "text/plain; charset=utf-8")
			w.Header().Set("Retry-After", "2")
			w.WriteHeader(http.StatusBadGateway)
			fmt.Fprintln(w, "The desktop is still starting. Reload this page in a few seconds.")
		},
	}
	s := &split{Listener: ln, web: make(chan net.Conn), media: r.serveTCP}
	go func() { log.Fatal(s.run()) }()
	srv := &http.Server{Handler: proxy, ReadHeaderTimeout: 15 * time.Second}
	log.Printf("listening on %s", ln.Addr())
	log.Fatal(srv.Serve(s))
}
