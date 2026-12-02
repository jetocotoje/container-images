# vchord-ext

[vchord](https://github.com/pgsty/vchord) extension images for CloudNativePG
[image volume extensions](https://cloudnative-pg.io/docs/current/imagevolume_extensions/). Each image holds only
vchord's library in `/lib`, its control and SQL files in `/share/extension` and its license in `/licenses`, taken from
the latest vchord release's `.deb` after checking it against the SHA-256 file published with that release.

Every build mounts these files into CloudNativePG's `standard` PostgreSQL image on `bookworm`, starts a server that
finds vchord only there, preloads it, builds a `vchordrq` index and checks that a query uses it. Before an image is
published, and weekly, CI also runs the Cluster below in kind with CloudNativePG's `standard` image on `trixie`, and the
same checks run in it.

## Image

`ghcr.io/jetocotoje/vchord-ext` for PostgreSQL 18 and 19, for example with vchord 1.5.0:

| Tag        | Points to a new build when                                         |
|------------|--------------------------------------------------------------------|
| `1.5.0-18` | the image is rebuilt, for example tested on a new PostgreSQL minor |
| `18`       | the above, or vchord releases a new version                        |

Both `linux/amd64` and `linux/arm64` are published under each tag. One image serves operand images on both `bookworm`
and `trixie`: the library needs only glibc 2.34, and both ship a newer glibc.

## Prerequisites

- CloudNativePG 1.27.1 or later, the first release that supports PostgreSQL 18. No CloudNativePG release lists
  PostgreSQL 19 as supported yet. 1.30 lists 15 to 18.
- An operand image with the same PostgreSQL major as the tag.
- Kubernetes 1.35 or later. On 1.33 and 1.34, enable the `ImageVolume` feature gate.
- A container runtime with image volume support: containerd 2.1 or later, or CRI-O 1.31 or later.
- pgvector, which vchord depends on. CloudNativePG's `standard` and `system` images ship it. With a `minimal` image,
  add CloudNativePG's [pgvector extension image](https://github.com/cloudnative-pg/postgres-extensions-containers)
  before vchord.

## CloudNativePG usage

Mount vchord, preload it and create the extension in the application database:

```yaml
apiVersion: postgresql.cnpg.io/v1
kind: Cluster
metadata:
  name: db
spec:
  instances: 3
  imageName: ghcr.io/cloudnative-pg/postgresql:18-standard-trixie
  postgresql:
    extensions:
      - name: vchord
        image:
          reference: ghcr.io/jetocotoje/vchord-ext:1.5.0-18
    shared_preload_libraries:
      - vchord
  bootstrap:
    initdb:
      postInitApplicationSQL:
        - CREATE EXTENSION IF NOT EXISTS vchord CASCADE;
  storage:
    size: 10Gi
```

## License and source

vchord is licensed under AGPL-3.0. Its source code for the version in an image's tag is the matching release tag of
[pgsty/vchord](https://github.com/pgsty/vchord), for example
[`1.5.0`](https://github.com/pgsty/vchord/tree/1.5.0).
