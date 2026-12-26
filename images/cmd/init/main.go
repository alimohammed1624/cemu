// cemu-init is process 1 of a cemu machine. It starts the programs in
// /usr/lib/cemu/services, restarts the ones that stop, collects finished
// processes and shuts everything down quickly on SIGTERM.
//
// A service is an executable script. Comment lines in it set options:
//
//	# cemu: user=root     run as root instead of as the desktop user
//	# cemu: with=desktop  restart together with that service
//	# cemu: if=AUDIO=on   start only when the setting has that value
package main

import (
	"bufio"
	"fmt"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"syscall"
	"time"
)

const (
	serviceDir = "/usr/lib/cemu/services"
	stateDir   = "/run/cemu/state"
	envFile    = "/run/cemu/env"
	window     = time.Minute
	limit      = 5 // restarts within the window before giving up
	grace      = 4 * time.Second
)

type service struct {
	name, path, with string
	root             bool
	pid              int
	starts           []time.Time
	next             time.Time // when to start again; zero means not planned
	failed           bool
}

func say(f string, a ...any) { fmt.Fprintf(os.Stderr, "cemu: "+f+"\n", a...) }

func (s *service) state(v string) {
	_ = os.WriteFile(filepath.Join(stateDir, s.name), []byte(v+"\n"), 0o644)
}

func load(env map[string]string) []*service {
	paths, _ := filepath.Glob(serviceDir + "/*")
	sort.Strings(paths)
	var out []*service
next:
	for _, p := range paths {
		f, err := os.Open(p)
		if err != nil {
			continue
		}
		_, name, _ := strings.Cut(filepath.Base(p), "-")
		s := &service{name: name, path: p}
		sc := bufio.NewScanner(f)
		for sc.Scan() && strings.HasPrefix(sc.Text(), "#") {
			opt, ok := strings.CutPrefix(sc.Text(), "# cemu: ")
			if !ok {
				continue
			}
			k, v, _ := strings.Cut(opt, "=")
			switch k {
			case "user":
				s.root = v == "root"
			case "with":
				s.with = v
			case "if":
				if n, want, _ := strings.Cut(v, "="); env[n] != want {
					f.Close()
					continue next
				}
			}
		}
		f.Close()
		s.next = time.Now()
		out = append(out, s)
	}
	return out
}

func readEnv() (map[string]string, []string, error) {
	b, err := os.ReadFile(envFile)
	if err != nil {
		return nil, nil, err
	}
	m := map[string]string{}
	var l []string
	for _, line := range strings.Split(strings.TrimRight(string(b), "\x00"), "\x00") {
		if k, v, ok := strings.Cut(line, "="); ok {
			m[k] = v
			l = append(l, line)
		}
	}
	return m, l, nil
}

// credential is the desktop user. With CEMU_KEEP_GROUPS=1 the groups the
// engine gave us are kept, because they cannot be set from inside.
func credential(env map[string]string) *syscall.Credential {
	id := func(s string) uint32 { n, _ := strconv.ParseUint(s, 10, 32); return uint32(n) }
	c := &syscall.Credential{Uid: id(env["CEMU_UID"]), Gid: id(env["CEMU_GID"]), NoSetGroups: env["CEMU_KEEP_GROUPS"] == "1"}
	for _, g := range strings.Fields(env["CEMU_GROUPS"]) {
		c.Groups = append(c.Groups, id(g))
	}
	return c
}

func (s *service) start(cred *syscall.Credential, env []string, home string) {
	s.next = time.Time{}
	s.starts = append(s.starts, time.Now())
	c := exec.Command(s.path)
	c.Env, c.Stdout, c.Stderr, c.Dir = env, os.Stdout, os.Stderr, home
	c.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	if s.root {
		c.Dir = "/"
	} else {
		c.SysProcAttr.Credential = cred
	}
	if err := c.Start(); err != nil {
		say("%s did not start: %v", s.name, err)
		s.plan()
		return
	}
	s.pid = c.Process.Pid
	s.state("running")
}

// plan decides whether and when a stopped service starts again.
func (s *service) plan() {
	now := time.Now()
	recent := s.starts[:0]
	for _, t := range s.starts {
		if now.Sub(t) < window {
			recent = append(recent, t)
		}
	}
	s.starts = recent
	if len(recent) > limit {
		s.failed = true
		s.state("failed")
		say("%s stopped %d times in a minute; giving up on it", s.name, len(recent))
		return
	}
	s.state("restarting")
	s.next = now.Add(time.Duration(len(recent)) * 300 * time.Millisecond)
}

func main() {
	if os.Getpid() != 1 {
		say("must be process 1 of the container")
		os.Exit(1)
	}
	env, list, err := readEnv()
	if err != nil {
		say("%v", err)
		os.Exit(1)
	}
	_ = os.MkdirAll(stateDir, 0o755)
	services, cred := load(env), credential(env)

	stop := make(chan os.Signal, 4)
	signal.Notify(stop, syscall.SIGTERM, syscall.SIGINT, syscall.SIGHUP)
	child := make(chan os.Signal, 1)
	signal.Notify(child, syscall.SIGCHLD)
	tick := time.NewTicker(100 * time.Millisecond)

	for {
		for _, s := range services {
			if s.pid == 0 && !s.failed && !s.next.IsZero() && time.Now().After(s.next) {
				s.start(cred, list, env["HOME"])
			}
		}
		select {
		case <-stop:
			shutdown()
		case <-child:
		case <-tick.C:
		}
		for {
			var ws syscall.WaitStatus
			pid, err := syscall.Wait4(-1, &ws, syscall.WNOHANG, nil)
			if pid <= 0 || err != nil {
				break
			}
			for _, s := range services {
				if s.pid != pid {
					continue
				}
				_ = syscall.Kill(-pid, syscall.SIGTERM) // what it left behind
				s.pid = 0
				if ws.ExitStatus() == 0 && s.root {
					s.state("done") // a finished setup step
					continue
				}
				say("%s stopped (%s)", s.name, why(ws))
				s.plan()
				for _, d := range services {
					if d.with == s.name && d.pid != 0 {
						_ = syscall.Kill(-d.pid, syscall.SIGTERM)
					}
				}
			}
		}
	}
}

func why(ws syscall.WaitStatus) string {
	if ws.Signaled() {
		return "signal " + ws.Signal().String()
	}
	return "exit code " + strconv.Itoa(ws.ExitStatus())
}

// others names the processes that are left.
func others() []string {
	var out []string
	files, _ := filepath.Glob("/proc/[0-9]*/comm")
	for _, f := range files {
		if b, err := os.ReadFile(f); err == nil && f != "/proc/1/comm" {
			out = append(out, strings.TrimSpace(string(b)))
		}
	}
	return out
}

func shutdown() {
	say("shutting down")
	_ = syscall.Kill(-1, syscall.SIGTERM)
	end := time.Now().Add(grace)
	for time.Now().Before(end) {
		pid, err := syscall.Wait4(-1, nil, syscall.WNOHANG, nil)
		if err == syscall.ECHILD {
			os.Exit(0)
		}
		if pid <= 0 {
			time.Sleep(20 * time.Millisecond)
		}
	}
	say("still running after %v: %s", grace, strings.Join(others(), ", "))
	_ = syscall.Kill(-1, syscall.SIGKILL)
	os.Exit(0)
}
