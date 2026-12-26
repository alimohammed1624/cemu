# Other people's software in the images

cemu's own code is under the [MIT licence](../LICENSE). The container images
also contain unmodified software with its own licences:

| What | Licence | Source |
| --- | --- | --- |
| [TailRemote](https://github.com/LewisOrton/tailremote) 2.5.0 | AGPL-3.0 | [Source of this release](https://github.com/LewisOrton/tailremote/tree/v2.5.0) |
| [Tailscale](https://github.com/tailscale/tailscale) 1.106.6 | BSD-3-Clause | [Source of this release](https://github.com/tailscale/tailscale/tree/v1.106.6) |
| [Go](https://go.dev)'s standard library, compiled into `cemu-relay` and `cemu-init` | BSD-3-Clause | [Source](https://github.com/golang/go) |
| Packages from Arch Linux or Ubuntu, and Firefox | Each its own, in `/usr/share/licenses` or `/usr/share/doc` | The distribution, and [Mozilla](https://www.mozilla.org/MPL/) |

TailRemote runs as a separate program. cemu neither links to it nor changes it,
and cemu isn't affiliated with TailRemote or Tailscale.

The images carry the licence texts of TailRemote, Tailscale, Go and cemu in
`/usr/share/licenses/cemu/`.
