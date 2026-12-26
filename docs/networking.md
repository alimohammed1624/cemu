# How the picture reaches your browser

## The problem

TailRemote serves its page over HTTP, and sends video, sound and input over
WebRTC. In its answer to the browser it names its own network address and a
random UDP port. In a container that does not work:

- **Rootless Podman** (pasta) gives the container the *host's* address. The
  browser sends its packets to the host, where nothing listens. Publishing a
  range of UDP ports does not help: the ports are on 127.0.0.1, but the answer
  still names the other address. Tested: the connection stays at `checking`.
- **Docker** gives the container a private address. A browser on the same Linux
  PC can reach it, so this happened to work in our test, but only over UDP and
  not from any other device.

## What cemu does

`cemu-relay` (`images/cmd/relay`, about 400 lines of Go, no libraries) sits in
front of TailRemote inside the container. TailRemote's own port is not published.

1. It forwards the web page and everything else unchanged.
2. In the answer it adds the address and port that the browser itself used.
3. It accepts the media on that same port, over UDP or TCP, and passes it on to
   TailRemote. A new connection must name a session that TailRemote just made.

So **one published port carries everything**. Publish it for TCP, and for UDP
too if you can: UDP copes better with a poor connection, and TCP is the fallback
and works through an SSH tunnel. The relay cannot see the picture: it is
encrypted between TailRemote and the browser.

It also gives every client its own loopback address, so TailRemote's lockout
after five wrong access codes hits the guesser and not you. With rootless Podman
or Docker's userland proxy, clients can still look alike to the container.

## Who can open it

| From | What is needed |
| --- | --- |
| The same PC | `-p 127.0.0.1:7443:7443/tcp -p 127.0.0.1:7443:7443/udp` |
| Another device through SSH | Nothing more: `ssh -L 7443:127.0.0.1:7443 you@pc`, then open the same address |
| Another device on the LAN | Publish on the PC's LAN address instead of 127.0.0.1, and allow the port (TCP and UDP) in the PC's firewall |
| Your tailnet | `NETWORK=tailscale`. No published port is needed |

On the LAN the page is plain HTTP. The picture and your typing are encrypted,
but **the access code is not**, and browsers switch off some features, such as
clipboard access, on plain HTTP pages that are not on 127.0.0.1. The code has
six characters. Use the LAN option only on a network you trust; SSH and Tailscale
have neither problem.

## Tailscale

The container runs its own `tailscaled` in userspace mode, so it needs no
`/dev/net/tun` and no added capability. `tailscale serve` provides HTTPS for the
page; the media goes straight to port 7443 of the machine's tailnet address.
The key is read from the file named by `TS_AUTHKEY_FILE`. Without a key,
`cemu-status` shows a login link. The login is kept in `/home`.
