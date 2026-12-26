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

## What the command line does

`cemu` (Python 3.10+, standard library only) turns options into an argument
list for Podman or Docker. It keeps no database: a machine is a container with
the label above, and its choices are a second label,
`io.github.alimohammed1624.cemu.plan` (JSON, never a secret). It acts only on
containers and volumes that carry the label.

| Thing | Name |
| --- | --- |
| Machine `work` | Container `cemu-work`, host name `work` |
| Its files | Volume `cemu-work-home` on `/home`, label value `home` |
| Its page | A free port from 7443 on `127.0.0.1`, TCP and UDP, to 7443 inside |

What it relies on in the image, beyond the tables above:

- **Ids.** Rootless Podman gets `--userns=keep-id:uid=1000,gid=1000 --user 0`.
  Docker gets `CEMU_UID` and `CEMU_GID` with the host user's ids.
- **GPU nodes that only a group may open.** Docker gets `--group-add` with the
  number of the node's group. Rootless Podman gets `--group-add keep-groups`,
  which works only as long as nothing calls `setgroups`; the image must start
  the desktop with those groups kept.
- **Addresses.** `CEMU_PUBLISHED` (`127.0.0.1:7450`) tells the machine its address
  on the host. The command line also corrects what `cemu-url` answers, and keeps
  the path and access code.
- **Tailscale.** The key is copied into the created container as
  `/etc/cemu/ts-authkey` (root, mode 600) through standard input, so it is in no
  argument, environment variable or host file. It stays there, readable only by
  root in the machine, because the image reads it at each start. Without a key,
  `cemu-status` carries Tailscale's login link in `errors`, and `cemu create`
  shows it.
- **The desktop user** is the one with the id `CEMU_UID`. `cemu run` and `cemu
  enter` go through `cemu-run`, which must keep standard input, the terminal and
  the exit code; the shell is the one in `/etc/passwd`.
- **Building.** `cemu create --build --distro X` builds `images/Containerfile.X`
  with `images/` as the context, tagged `localhost/cemu:X`.
- **The GPU check** uses `vulkaninfo` and, when present, `vainfo`.

Autostart is a restart policy on Docker. On Podman it is a small systemd user
unit that starts the existing container, not a Quadlet file: Quadlet makes a new
container at each start, which would lose what was installed outside `/home`.

On hosts that enforce SELinux, a machine with a shared folder, or with a GPU that
the policy does not allow, runs with `label=disable`. The alternative, relabelling
the user's own files, would be a change outside the machine.

## What the image does

- **Desktops.** `DESKTOP` is `xfce` (default: XFCE's panel, files and terminal on
  the labwc compositor) or `sway`.
- **`cemu-status --json`** exits with 0 only when `ready` is true. `url` never holds
  the access code. `errors` is empty when nothing is wrong. `encoder` is the name
  TailRemote gives: `vaapi`, `nvenc`, or a software one such as `sw_h264`.
- **`cemu-url`** uses `CEMU_PUBLISHED` when set, and `127.0.0.1:CEMU_PORT` otherwise.
- **The access code** is made by TailRemote at the first start and kept in the
  user's home. It isn't in the log, `inspect` or an image layer.
- **Processes.** `cemu-init` (process 1) runs `/usr/lib/cemu/services` in order,
  restarts what stops, and gives up on a part that stops more than five times in
  a minute. On SIGTERM it ends everything within about four seconds.
- **Privileges.** None are added, and no seccomp exception. `sudo` asks for no
  password. Firefox keeps its system call sandbox on both engines. On Docker it
  cannot also use user namespaces, because Docker's default profile blocks them.
- **Default distro: Arch.** Both pass the same tests. Arch has the newer graphics
  drivers, which matters most for new cards. Ubuntu is smaller.
- **First start on rootless Podman** can take minutes on a busy or slow disk:
  `keep-id` makes Podman copy the image once with the right owner.
- **`/dev/shm`** should be 1 GB (`--shm-size 1g`), or the web browser may crash.
