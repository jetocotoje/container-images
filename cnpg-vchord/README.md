# cnpg-vchord

CloudNativePG PostgreSQL operand images with the [vchord](https://github.com/pgsty/vchord) vector search extension.
Each image is a CloudNativePG `ghcr.io/cloudnative-pg/postgresql` image with the latest vchord release installed from
its `.deb`, checked against the SHA-256 file published with that release. Every build starts a server with vchord
preloaded, builds a `vchordrq` index and checks that a query uses it.

Before an image is published, CI runs it in CloudNativePG and tests two upgrades, also weekly:

- a database on TensorChord's `18.6-1.1.1` image switched to the `18-standard-bookworm` image;
- a database on each 18 image upgraded in place to the 19 image of the same flavour and OS.

Each test then checks that `ALTER EXTENSION vchord UPDATE` reaches the image's vchord version and that queries still
use the existing `vchordrq` index.

## Image

`ghcr.io/jetocotoje/cnpg-vchord` for PostgreSQL 18 and 19, on Debian `bookworm` and `trixie`, built on CloudNativePG's
`standard` flavour. It has no Barman Cloud, so clusters back up through the
[Barman Cloud plugin](https://cloudnative-pg.io/plugin-barman-cloud/) or another backup method. There are no images
of CloudNativePG's deprecated `system` flavour.

Tags, for example for PostgreSQL 18.7 with vchord 1.5.0 on `bookworm`:

| Tag                            | Points to a new build when                                     |
|--------------------------------|----------------------------------------------------------------|
| `18.7-1.5.0-standard-bookworm` | CloudNativePG refreshes the PostgreSQL 18.7 base image         |
| `18.7-standard-bookworm`       | the above, or vchord releases a new version                    |
| `18-standard-bookworm`         | the above, or PostgreSQL releases a new 18 minor               |

There is no `latest` or bare `18` tag. Both `linux/amd64` and `linux/arm64` are published under each tag.

## CloudNativePG usage

Preload vchord and create the extension in the application database:

```yaml
apiVersion: postgresql.cnpg.io/v1
kind: Cluster
metadata:
  name: db
spec:
  instances: 3
  imageName: ghcr.io/jetocotoje/cnpg-vchord:18.7-1.5.0-standard-bookworm
  postgresql:
    shared_preload_libraries:
      - vchord
  bootstrap:
    initdb:
      postInitApplicationSQL:
        - CREATE EXTENSION IF NOT EXISTS vchord CASCADE;
  storage:
    size: 10Gi
```

`CASCADE` also creates the `vector` extension (pgvector), which the CloudNativePG base image ships.

## Switching from TensorChord's images

TensorChord's `ghcr.io/tensorchord/cloudnative-vectorchord` images are CloudNativePG's `system` flavour on `bookworm`,
so switch to a `-standard-bookworm` tag. These images start at PostgreSQL 18. Clusters on an older major upgrade to 18
on TensorChord's images first.

1. A cluster that backs up with `.spec.backup.barmanObjectStore` needs Barman Cloud in the image. Move its backups to
   the [Barman Cloud plugin](https://cloudnative-pg.io/plugin-barman-cloud/) while still on TensorChord's image.
2. Before switching, take a backup and check the vchord version in each database that uses it:
   `SELECT extversion FROM pg_extension WHERE extname = 'vchord';`. Upgrading from 1.0.0 or earlier drops every
   `scalar8` column with its data. On such a database, list those columns with
   `SELECT attrelid::regclass, attname FROM pg_attribute JOIN pg_class ON pg_class.oid = attrelid WHERE atttypid = 'scalar8'::regtype AND relkind IN ('r', 'p', 'm') AND NOT attisdropped;`
   and move their data to another type while still on TensorChord's image.
3. Read the [vchord release notes](https://github.com/pgsty/vchord/releases) between your old and new versions for
   indexes that need a `REINDEX`.
4. Set `imageName` to a tag with the same PostgreSQL major and an equal or newer minor, for example
   `ghcr.io/jetocotoje/cnpg-vchord:18.7-1.5.0-standard-bookworm`. CloudNativePG restarts the instances on the new image.
5. In each database that uses vchord, run `ALTER EXTENSION vchord UPDATE;`. The image ships upgrade scripts from
   every earlier vchord release.

## License and source

vchord is licensed under AGPL-3.0. Its source code for the version in an image's tag is the matching release tag of
[pgsty/vchord](https://github.com/pgsty/vchord), for example
[`1.5.0`](https://github.com/pgsty/vchord/tree/1.5.0). The CloudNativePG base images come from
[cloudnative-pg/postgres-containers](https://github.com/cloudnative-pg/postgres-containers).
