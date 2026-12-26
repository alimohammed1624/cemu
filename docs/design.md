# cemu design

cemu gives you a Linux desktop machine in a browser tab, like a VM-in-a-container
project does, but the machine is an ordinary container. There is no QEMU and no
VNC. The host's GPU is shared directly, and the picture is sent by
[TailRemote](https://github.com/LewisOrton/tailremote).

## Rules

- Clean room: no code from dockur, qemus or TailRemote is copied or read. Public
  documentation is fine. TailRemote (AGPL-3.0) is an unmodified release package,
  pinned by version and SHA-256, run as a separate program.
- Never `--privileged`. Published ports listen on 127.0.0.1 unless the user asks.
- Works with rootless Podman first, and with Docker.
- A missing GPU is a clear message and software rendering, not a failure.

## Contract between image and command line

The image must be usable with plain `podman run` or Compose. The `cemu` command
only makes that comfortable.

| Setting | Default | Meaning |
| --- | --- | --- |
| `CEMU_USER` | `cemu` | Login name of the desktop user, with sudo |
| `CEMU_UID`, `CEMU_GID` | `1000` | Its ids |
| `RESOLUTION` | `1920x1080` | Size of the screen |
| `DESKTOP` | image's choice | Which installed desktop to start |
| `GPU` | `auto` | `auto`, `on` (fail without one) or `off` |
| `AUDIO` | `on` | `on` or `off` |
| `NETWORK` | `direct` | `direct` (address and access code) or `tailscale` (the container is its own tailnet machine) |
| `TS_AUTHKEY_FILE`, `TS_HOSTNAME` | none | For `tailscale` |
| `CEMU_PORT` | `7443` | Web port inside the container |

| Path or command in the container | Meaning |
| --- | --- |
| `/home` | Volume with the user's files |
| `/shared` | Optional host folder |
| `cemu-status --json` | `ready`, `url`, `gpu` (`vendor`, `name`, `render_node`, `vulkan`, `encoder`), `desktop`, `audio`, `network`, `errors` |
| `cemu-url` | Prints the address to open, with its access code |
| `cemu-run COMMAND...` | Runs a program as the desktop user inside the running desktop |
| label `io.github.alimohammed1624.cemu` | `machine` on containers made by the command line |

Image names: `ghcr.io/alimohammed1624/cemu:<distro>`, with `latest` for the default one.
