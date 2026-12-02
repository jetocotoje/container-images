#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock


SCRIPT = pathlib.Path(__file__).with_name("render_extra_tags.py")
SPEC = importlib.util.spec_from_file_location("render_extra_tags", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
renderer = importlib.util.module_from_spec(SPEC)
sys.modules["render_extra_tags"] = renderer
SPEC.loader.exec_module(renderer)


class ParseArgsTest(unittest.TestCase):
    def test_strips_pinned_digest_from_arg_values(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dockerfile = pathlib.Path(tmp) / "Dockerfile"
            dockerfile.write_text(
                "ARG JELLYFIN_VERSION=10.11.11@sha256:"
                + "a" * 64
                + "\nARG OTHER=keep\n"
            )

            values = renderer.parse_args(dockerfile, ["JELLYFIN_VERSION", "OTHER"])

        self.assertEqual(values, {"JELLYFIN_VERSION": "10.11.11", "OTHER": "keep"})

    def test_returns_empty_for_missing_dockerfile(self) -> None:
        values = renderer.parse_args(pathlib.Path("/nonexistent/Dockerfile"), ["X"])

        self.assertEqual(values, {})


class RenderTagsTest(unittest.TestCase):
    def test_renders_fully_substituted_templates(self) -> None:
        tags = renderer.render_tags(
            "ghcr.io/acme/app",
            ["{VERSION}", "{VERSION}-extra"],
            ["VERSION"],
            {"VERSION": "1.2.3"},
        )

        self.assertEqual(
            tags, ["ghcr.io/acme/app:1.2.3", "ghcr.io/acme/app:1.2.3-extra"]
        )

    def test_skips_templates_with_missing_values(self) -> None:
        tags = renderer.render_tags("ghcr.io/acme/app", ["{VERSION}"], ["VERSION"], {})

        self.assertEqual(tags, [])


class VariantTagsTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = pathlib.Path(tmp.name)
        (self.dir / "Dockerfile").write_text(
            "ARG PG_VERSION=18.6\nARG VCHORD_VERSION=1.1.1\n"
        )
        (self.dir / "service.json").write_text(
            json.dumps(
                {
                    "versionArgs": ["PG_VERSION", "VCHORD_VERSION"],
                    "tagTemplates": [
                        "{PG_VERSION}-{VCHORD_VERSION}-{OS}",
                        "{PG_MAJOR}-{OS}",
                    ],
                }
            )
        )

    def render(self, build_args: str) -> str:
        output = self.dir / "github_output"
        output.write_text("")
        with mock.patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}):
            renderer.main(
                [
                    "--service-dir", str(self.dir),
                    "--dockerfile", str(self.dir / "Dockerfile"),
                    "--image", "ghcr.io/acme/pg",
                    "--build-args", build_args,
                ]
            )
        return output.read_text()

    def test_each_variant_gets_tags_from_its_build_args(self) -> None:
        self.assertEqual(
            self.render("PG_VERSION=18.7\nPG_MAJOR=18\nOS=bookworm"),
            "extra_tags<<EOF\n"
            "ghcr.io/acme/pg:18.7-1.1.1-bookworm\n"
            "ghcr.io/acme/pg:18-bookworm\n"
            "EOF\n",
        )
        self.assertEqual(
            self.render("PG_VERSION=19.1\nPG_MAJOR=19\nOS=trixie"),
            "extra_tags<<EOF\n"
            "ghcr.io/acme/pg:19.1-1.1.1-trixie\n"
            "ghcr.io/acme/pg:19-trixie\n"
            "EOF\n",
        )

    def test_strips_pinned_digest_from_build_args(self) -> None:
        output = self.render(
            "PG_VERSION=19.1@sha256:" + "b" * 64 + "\nPG_MAJOR=19\nOS=trixie"
        )

        self.assertIn("ghcr.io/acme/pg:19.1-1.1.1-trixie\n", output)


if __name__ == "__main__":
    unittest.main()
