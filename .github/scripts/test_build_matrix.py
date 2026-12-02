#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


SCRIPT = pathlib.Path(__file__).with_name("build_matrix.py")
SPEC = importlib.util.spec_from_file_location("build_matrix", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
builder = importlib.util.module_from_spec(SPEC)
sys.modules["build_matrix"] = builder
SPEC.loader.exec_module(builder)


def service(platforms: str) -> dict[str, str]:
    return {
        "name": "librespeed",
        "dir": "librespeed",
        "context": "librespeed",
        "dockerfile": "librespeed/Dockerfile",
        "platforms": platforms,
        "smoke": "false",
    }


CACHE = "ghcr.io/o/r/buildcache"


class PlatformRunnerTest(unittest.TestCase):
    def test_arm64_maps_to_native_arm_runner(self) -> None:
        self.assertEqual(builder.platform_runner("linux/arm64"), "ubuntu-24.04-arm")

    def test_amd64_and_unknown_platforms_use_default_runner(self) -> None:
        self.assertEqual(builder.platform_runner("linux/amd64"), builder.DEFAULT_RUNNER)
        self.assertEqual(builder.platform_runner("linux/riscv64"), builder.DEFAULT_RUNNER)


class ExpandMatrixEntriesTest(unittest.TestCase):
    def test_expands_each_service_into_one_entry_per_platform(self) -> None:
        entries = builder.expand_matrix_entries(
            [service("linux/amd64,linux/arm64")], CACHE
        )

        self.assertEqual(len(entries), 2)
        by_platform = {entry["platform"]: entry for entry in entries}
        self.assertEqual(
            set(by_platform),
            {"linux/amd64", "linux/arm64"},
        )
        for platform, entry in by_platform.items():
            self.assertEqual(entry["name"], "librespeed")
            self.assertEqual(entry["dir"], "librespeed")
            self.assertEqual(entry["context"], "librespeed")
            self.assertEqual(entry["dockerfile"], "librespeed/Dockerfile")
            self.assertEqual(entry["slug"], platform.replace("/", "-"))
            self.assertEqual(
                entry["cache_ref"], f"{CACHE}:librespeed-{platform.replace('/', '-')}"
            )
            self.assertEqual(entry["smoke"], "false")
        self.assertEqual(by_platform["linux/arm64"]["runner"], "ubuntu-24.04-arm")
        self.assertEqual(
            by_platform["linux/amd64"]["runner"], builder.DEFAULT_RUNNER
        )

    def test_skips_blank_platform_entries(self) -> None:
        self.assertEqual(builder.expand_matrix_entries([service("")], CACHE), [])
        self.assertEqual(
            builder.expand_matrix_entries([service("linux/amd64,")], CACHE),
            [
                {
                    "name": "librespeed",
                    "dir": "librespeed",
                    "context": "librespeed",
                    "dockerfile": "librespeed/Dockerfile",
                    "platform": "linux/amd64",
                    "slug": "linux-amd64",
                    "runner": builder.DEFAULT_RUNNER,
                    "cache_ref": f"{CACHE}:librespeed-linux-amd64",
                    "smoke": "false",
                }
            ],
        )


class LoadServicesTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(tmp.name)
        for name, cfg in {
            "floppy": {},
            "lidarr": {"scheduledRebuild": True},
            "opencloud": {"scheduledRebuild": False},
            "prowlarr": {"smokeEveryBuild": True},
        }.items():
            pathlib.Path(name).mkdir()
            pathlib.Path(name, "service.json").write_text(json.dumps(cfg))

    def test_loads_every_service_by_default(self) -> None:
        names = [svc["name"] for svc in builder.load_services()]

        self.assertEqual(names, ["floppy", "lidarr", "opencloud", "prowlarr"])

    def test_rebuild_keeps_services_with_scheduled_rebuild(self) -> None:
        names = [svc["name"] for svc in builder.load_services(rebuild=True)]

        self.assertEqual(names, ["lidarr"])

    def test_smokes_only_services_with_smoke_every_build(self) -> None:
        smoke = {svc["name"]: svc["smoke"] for svc in builder.load_services()}

        self.assertEqual(
            smoke,
            {"floppy": "false", "lidarr": "false", "opencloud": "false", "prowlarr": "true"},
        )

    def test_smokes_every_service_in_a_rebuild(self) -> None:
        smoke = [svc["smoke"] for svc in builder.load_services(rebuild=True)]

        self.assertEqual(smoke, ["true"])


class VariantMatrixTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(tmp.name)
        for name, cfg in {
            "plain": {"scheduledRebuild": True},
            "pg": {
                "scheduledRebuild": True,
                "platforms": ["linux/amd64", "linux/arm64"],
                "variants": {
                    "18-bookworm": {"PG_MAJOR": "18", "OS": "bookworm"},
                    "19-trixie": {"PG_MAJOR": "19", "OS": "trixie"},
                },
            },
        }.items():
            pathlib.Path(name).mkdir()
            pathlib.Path(name, "service.json").write_text(json.dumps(cfg))
        output = pathlib.Path(tmp.name, "github_output")
        output.touch()
        with mock.patch.dict(
            os.environ,
            {"REBUILD": "true", "GITHUB_OUTPUT": str(output), "CACHE_REPO": CACHE},
        ):
            builder.main()
        lines = output.read_text().splitlines()
        self.build = json.loads(lines[0].removeprefix("matrix="))["include"]
        self.merge = json.loads(lines[1].removeprefix("merge_matrix="))["include"]

    def test_merge_matrix_has_one_entry_per_variant(self) -> None:
        pg = [entry for entry in self.merge if entry["name"] == "pg"]

        self.assertEqual(
            [(e["variant"], e["key"], e["build_args"], e["platforms"]) for e in pg],
            [
                ("18-bookworm", "pg-18-bookworm", "PG_MAJOR=18\nOS=bookworm", "linux/amd64,linux/arm64"),
                ("19-trixie", "pg-19-trixie", "PG_MAJOR=19\nOS=trixie", "linux/amd64,linux/arm64"),
            ],
        )

    def test_build_matrix_has_one_entry_per_variant_and_platform(self) -> None:
        pg = [entry for entry in self.build if entry["name"] == "pg"]

        self.assertEqual(
            [(e["key"], e["slug"], e["build_args"]) for e in pg],
            [
                ("pg-18-bookworm", "linux-amd64", "PG_MAJOR=18\nOS=bookworm"),
                ("pg-18-bookworm", "linux-arm64", "PG_MAJOR=18\nOS=bookworm"),
                ("pg-19-trixie", "linux-amd64", "PG_MAJOR=19\nOS=trixie"),
                ("pg-19-trixie", "linux-arm64", "PG_MAJOR=19\nOS=trixie"),
            ],
        )

    def test_service_without_variants_keeps_its_entries(self) -> None:
        self.assertIn(
            {
                "name": "plain",
                "dir": "plain",
                "context": "plain",
                "dockerfile": "plain/Dockerfile",
                "platforms": "linux/amd64",
                "smoke": "true",
            },
            self.merge,
        )
        self.assertIn(
            {
                "name": "plain",
                "dir": "plain",
                "context": "plain",
                "dockerfile": "plain/Dockerfile",
                "platform": "linux/amd64",
                "slug": "linux-amd64",
                "runner": builder.DEFAULT_RUNNER,
                "cache_ref": f"{CACHE}:plain-linux-amd64",
                "smoke": "true",
            },
            self.build,
        )


class VariantTagErrorsTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(tmp.name)

    def write(self, name: str, cfg: dict) -> None:
        pathlib.Path(name).mkdir()
        pathlib.Path(name, "Dockerfile").write_text("ARG VCHORD_VERSION=1.1.1\n")
        pathlib.Path(name, "service.json").write_text(
            json.dumps({"versionArgs": ["VCHORD_VERSION"], **cfg})
        )

    def errors(self, templates: list[str]) -> list[str]:
        self.write(
            "pg",
            {
                "tagTemplates": templates,
                "variants": {
                    "18-bookworm": {"PG_MAJOR": "18", "OS": "bookworm"},
                    "19-bookworm": {"PG_MAJOR": "19", "OS": "bookworm"},
                },
            },
        )
        return builder.variant_tag_errors(builder.load_services())

    def test_accepts_distinct_filled_tags(self) -> None:
        self.assertEqual(self.errors(["{VCHORD_VERSION}-{PG_MAJOR}", "{PG_MAJOR}"]), [])

    def test_rejects_a_tag_rendered_by_two_variants(self) -> None:
        self.assertEqual(
            self.errors(["{PG_MAJOR}-{OS}", "{OS}"]),
            ["pg-19-bookworm: tag 'bookworm' is also rendered for pg-18-bookworm"],
        )

    def test_rejects_latest(self) -> None:
        self.assertIn(
            "pg-18-bookworm: tag template 'latest' renders 'latest', "
            "which variants must not publish",
            self.errors(["{PG_MAJOR}", "latest"]),
        )

    def test_rejects_a_template_with_unfilled_values(self) -> None:
        self.assertEqual(
            self.errors(["{PG_MAJOR}-{FLAVOUR}"]),
            [
                "pg-18-bookworm: tag template '{PG_MAJOR}-{FLAVOUR}' renders "
                "'18-{FLAVOUR}', which still has unfilled values",
                "pg-19-bookworm: tag template '{PG_MAJOR}-{FLAVOUR}' renders "
                "'19-{FLAVOUR}', which still has unfilled values",
            ],
        )

    def test_ignores_services_without_variants(self) -> None:
        self.write("plain", {"tagTemplates": ["{MISSING}", "latest"]})

        self.assertEqual(builder.variant_tag_errors(builder.load_services()), [])

    def test_main_fails_before_emitting_a_matrix(self) -> None:
        self.write(
            "pg",
            {
                "scheduledRebuild": True,
                "tagTemplates": ["{OS}"],
                "variants": {"a": {"OS": "bookworm"}, "b": {"OS": "bookworm"}},
            },
        )
        output = pathlib.Path("github_output")
        output.touch()
        with mock.patch.dict(
            os.environ,
            {"REBUILD": "true", "GITHUB_OUTPUT": str(output), "CACHE_REPO": CACHE},
        ):
            self.assertEqual(builder.main(), 1)
        self.assertEqual(output.read_text(), "")


class ClusterTestEntriesTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(tmp.name)
        pathlib.Path("pg").mkdir()
        pathlib.Path("pg", "Dockerfile").write_text("ARG VCHORD_VERSION=1.5.0\n")
        self.cfg = {
            "versionArgs": ["VCHORD_VERSION"],
            "tagTemplates": ["{PG_VERSION}-{VCHORD_VERSION}", "{PG_VERSION}"],
            "variants": {
                "18": {"PG_VERSION": "18.7"},
                "19": {"PG_VERSION": "19.0"},
            },
            "clusterTests": [
                {"script": "t.sh", "fromImage": "ghcr.io/old/pg:18.6-1.1.1@sha256:abc", "toVariant": "18"},
                {"script": "t.sh", "fromVariant": "18", "toVariant": "19"},
            ],
        }
        self.write()

    def write(self) -> None:
        pathlib.Path("pg", "service.json").write_text(json.dumps(self.cfg))

    def entries(self, selected: set[str], rebuild: bool = False) -> list[dict[str, str]]:
        return builder.cluster_test_entries(
            builder.load_services(), selected, rebuild, CACHE
        )

    def test_builds_variants_and_pulls_external_images_under_local_names(self) -> None:
        self.assertEqual(
            self.entries({"pg"}),
            [
                {
                    "name": "pg",
                    "dir": "pg",
                    "context": "pg",
                    "dockerfile": "pg/Dockerfile",
                    "script": "t.sh",
                    "platform": "linux/amd64",
                    "runner": builder.DEFAULT_RUNNER,
                    "to_image": "localhost/pg:18.7-1.5.0",
                    "to_key": "pg-18",
                    "to_cache_ref": f"{CACHE}:pg-18-linux-amd64",
                    "to_build_args": "PG_VERSION=18.7",
                    "env": "PG_VERSION=18.7\nVCHORD_VERSION=1.5.0",
                    "from_pull": "ghcr.io/old/pg:18.6-1.1.1@sha256:abc",
                    "from_image": "localhost/pg:18.6-1.1.1",
                    "title": "ghcr.io/old/pg:18.6-1.1.1 to 18",
                },
                {
                    "name": "pg",
                    "dir": "pg",
                    "context": "pg",
                    "dockerfile": "pg/Dockerfile",
                    "script": "t.sh",
                    "platform": "linux/amd64",
                    "runner": builder.DEFAULT_RUNNER,
                    "to_image": "localhost/pg:19.0-1.5.0",
                    "to_key": "pg-19",
                    "to_cache_ref": f"{CACHE}:pg-19-linux-amd64",
                    "to_build_args": "PG_VERSION=19.0",
                    "env": "PG_VERSION=19.0\nVCHORD_VERSION=1.5.0",
                    "from_image": "localhost/pg:18.7-1.5.0",
                    "from_key": "pg-18",
                    "from_cache_ref": f"{CACHE}:pg-18-linux-amd64",
                    "from_build_args": "PG_VERSION=18.7",
                    "title": "18 to 19",
                },
            ],
        )

    def test_a_test_without_a_source_image_loads_only_its_target_with_its_env(self) -> None:
        self.cfg["clusterTests"] = [
            {"script": "t.sh", "toVariant": "18", "env": {"PG_VERSION": "18.6", "OS": "trixie"}}
        ]
        self.write()

        [entry] = self.entries({"pg"})

        self.assertEqual(entry["title"], "pg 18")
        self.assertEqual(entry["to_image"], "localhost/pg:18.7-1.5.0")
        self.assertEqual(entry["env"], "OS=trixie\nPG_VERSION=18.6\nVCHORD_VERSION=1.5.0")
        self.assertNotIn("from_image", entry)

    def test_skips_unselected_services_outside_a_rebuild(self) -> None:
        self.assertEqual(self.entries(set()), [])

    def test_rejects_an_unknown_variant(self) -> None:
        self.cfg["clusterTests"] = [{"script": "t.sh", "fromVariant": "17", "toVariant": "18"}]
        self.write()

        with self.assertRaisesRegex(ValueError, "fromVariant '17' is not a variant"):
            self.entries({"pg"})

    def rebuild_output(self) -> dict[str, str]:
        output = pathlib.Path("github_output")
        output.touch()
        with mock.patch.dict(
            os.environ,
            {"REBUILD": "true", "GITHUB_OUTPUT": str(output), "CACHE_REPO": CACHE},
        ):
            self.assertEqual(builder.main(), 0)
        return dict(line.split("=", 1) for line in output.read_text().splitlines())

    def test_marks_merge_entries_of_services_with_emitted_tests(self) -> None:
        self.cfg["scheduledRebuild"] = True
        self.write()
        pathlib.Path("other").mkdir()
        pathlib.Path("other", "service.json").write_text('{"scheduledRebuild": true}')

        merge = json.loads(self.rebuild_output()["merge_matrix"])["include"]

        self.assertEqual(
            {(svc["name"], svc.get("cluster_tested")) for svc in merge},
            {("pg", "true"), ("other", None)},
        )

    def test_rebuild_emits_tests_for_a_service_it_does_not_rebuild(self) -> None:
        lines = self.rebuild_output()

        self.assertEqual(json.loads(lines["matrix"]), {"include": []})
        self.assertEqual(len(json.loads(lines["cluster_test_matrix"])["include"]), 2)
        self.assertEqual(lines["has_cluster_tests"], "true")


class SelectServicesTest(unittest.TestCase):
    def test_selects_services_whose_dir_changed(self) -> None:
        selected = builder.select_services([service("linux/amd64")], ["librespeed", ".github"])

        self.assertEqual([svc["name"] for svc in selected], ["librespeed"])

    def test_selects_nothing_when_no_service_dir_changed(self) -> None:
        self.assertEqual(
            builder.select_services([service("linux/amd64")], [".github", "renovate.json"]),
            [],
        )


class LoadDirsFromStdoutTest(unittest.TestCase):
    def test_ignores_top_level_and_service_readmes(self) -> None:
        stdout = "README.md\ncnpg-vchord/README.md\nlidarr/README\njellyfin/Dockerfile\n"

        self.assertEqual(builder.load_dirs_from_stdout(stdout), ["jellyfin"])

    def test_keeps_readmes_below_a_service_dir(self) -> None:
        stdout = "bgutil/files/README.md\n"

        self.assertEqual(builder.load_dirs_from_stdout(stdout), ["bgutil"])


class ChangedTopLevelDirsTest(unittest.TestCase):
    def test_moving_a_file_out_of_a_service_reports_the_service(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(tmp.name)

        def git(*args: str) -> str:
            return subprocess.run(
                ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()

        git("init", "-q")
        pathlib.Path("librespeed").mkdir()
        pathlib.Path("librespeed", "entrypoint.sh").write_text("echo hi\n")
        git("add", ".")
        git("commit", "-qm", "init")
        base = git("rev-parse", "HEAD")
        pathlib.Path(".github").mkdir()
        git("mv", "librespeed/entrypoint.sh", ".github/entrypoint.sh")
        git("commit", "-qm", "move")

        self.assertEqual(
            builder.changed_top_level_dirs(base), [".github", "librespeed"]
        )


class WriteOutputTest(unittest.TestCase):
    def test_writes_both_matrices_and_has_work(self) -> None:
        with tempfile.NamedTemporaryFile("r", suffix=".out") as fh:
            os.environ["GITHUB_OUTPUT"] = fh.name
            try:
                builder.write_output(
                    {"include": [{"name": "librespeed", "platform": "linux/arm64"}]},
                    {"include": [{"name": "librespeed"}]},
                    True,
                    {"include": []},
                )
                fh.seek(0)
                lines = fh.read().splitlines()
            finally:
                del os.environ["GITHUB_OUTPUT"]

        self.assertEqual(len(lines), 5)
        self.assertEqual(
            json.loads(lines[0].removeprefix("matrix=")),
            {"include": [{"name": "librespeed", "platform": "linux/arm64"}]},
        )
        self.assertEqual(
            json.loads(lines[1].removeprefix("merge_matrix=")),
            {"include": [{"name": "librespeed"}]},
        )
        self.assertEqual(lines[2], "has_work=true")
        self.assertEqual(lines[3], 'cluster_test_matrix={"include": []}')
        self.assertEqual(lines[4], "has_cluster_tests=false")


if __name__ == "__main__":
    unittest.main()
