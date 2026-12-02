#!/usr/bin/env python3
"""
Discover buildable services and emit GitHub Actions matrix payloads.

The previous inline bash script grew unwieldy and was error-prone when the
repository state changed (e.g., missing base commit or filenames containing
spaces).  This Python version keeps the same behaviour but in a clearer form,
adds better logging, and handles edge-cases like zero SHAs.

Two matrices are emitted: ``matrix`` expands each selected service into one
entry per target platform (each pinned to a runner that executes that platform
natively), and ``merge_matrix`` has one entry per published image for the job
that stitches the per-platform digests into a multi-platform manifest.

Otherwise only services whose directory changed are selected; a diff that
touches no service directory selects none. A README at the top level or
directly in a service directory counts as no change.

With ``REBUILD=true`` the selection ignores changes and takes every service
whose ``service.json`` sets ``"scheduledRebuild": true``.

Each entry's ``smoke`` says whether the build is smoke-tested before it is
published: always in a rebuild, and on every event for services whose
``service.json`` sets ``"smokeEveryBuild": true``.

A service whose ``service.json`` sets ``"variants": {"<variant>": {"<ARG>":
"<value>"}}`` publishes one image per variant. Only variant entries carry
``variant``, ``key`` (``<service>-<variant>``, unique per published image) and
``build_args`` (``ARG=value`` lines).

Build and cluster test entries name their registry build cache, under the
``CACHE_REPO`` repository, so that both jobs share one cache per image and
platform.

A service whose ``service.json`` lists ``clusterTests`` gets one
``cluster_test_matrix`` entry per test when it is selected and in every
rebuild, whether or not it sets ``scheduledRebuild``. Tests run on
linux/amd64. Each test names a ``script`` in the service directory, a
``toVariant``, optionally a ``fromVariant`` or an external ``fromImage``, and
an optional ``env`` object. The workflow runs ``<service>/<script>
[FROM_IMAGE] TO_IMAGE`` with the images loaded under ``localhost/`` names and
with ``env``, the target variant's build args and ``versionArgs`` overridden
by the test's ``env``, in its environment. Merge entries of a service with
emitted tests carry ``cluster_tested`` so that a failed test stops their
publishing.
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
from typing import Dict, Iterable, List, Sequence, Set, Tuple

import render_extra_tags as renderer

ZERO_SHA = "0" * 40
IGNORED_READMES = {"README", "README.md"}
# Platforms need a runner that executes them natively; anything unlisted
# fails fast on the default runner instead of silently falling back to QEMU.
PLATFORM_RUNNERS = {
    "linux/arm64": "ubuntu-24.04-arm",
}
DEFAULT_RUNNER = "ubuntu-latest"
CLUSTER_TEST_PLATFORM = "linux/amd64"


def log(msg: str) -> None:
    print(msg, flush=True)


def run_git(
    args: Sequence[str], check: bool = True
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        ["git", *args],
        text=True,
        capture_output=True,
        check=False,
    )
    if check and proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc


def load_dirs_from_stdout(stdout: str) -> List[str]:
    dirs: Set[str] = set()
    for line in stdout.splitlines():
        if not line:
            continue
        parts = line.split("/")
        top_level_or_service_file = len(parts) <= 2
        if top_level_or_service_file and parts[-1] in IGNORED_READMES:
            continue
        dirs.add(parts[0])
    return sorted(dirs)


def tracked_top_level_dirs() -> List[str]:
    proc = run_git(["ls-files"])
    return load_dirs_from_stdout(proc.stdout)


def changed_top_level_dirs(base: str | None) -> List[str]:
    if not base or base == ZERO_SHA:
        log("No usable base SHA; treating all tracked dirs as changed.")
        return tracked_top_level_dirs()

    log(f"Fetching base commit {base} for diff comparison.")
    run_git(["fetch", "origin", base, "--depth=1"], check=False)

    diff = run_git(
        ["diff", "--name-only", "--no-renames", f"{base}...HEAD"], check=False
    )
    if diff.returncode != 0:
        log(
            f"git diff failed ({diff.stderr.strip() or diff.returncode}); "
            "falling back to building all services."
        )
        return tracked_top_level_dirs()

    return load_dirs_from_stdout(diff.stdout)


def load_services(rebuild: bool = False) -> List[Dict[str, str]]:
    services: List[Dict[str, str]] = []
    for cfg_path in sorted(pathlib.Path(".").glob("*/service.json")):
        dir_path = cfg_path.parent
        name = dir_path.name
        cfg = json.loads(cfg_path.read_text())
        if rebuild and cfg.get("scheduledRebuild") is not True:
            continue

        context = cfg.get("context", str(dir_path))
        dockerfile = cfg.get("dockerfile")
        dockerfile_path = (
            str(dir_path / dockerfile) if dockerfile else str(dir_path / "Dockerfile")
        )

        platforms = cfg.get("platforms")
        platforms_value = (
            ",".join(platforms)
            if isinstance(platforms, list) and platforms
            else "linux/amd64"
        )

        svc = {
            "name": name,
            "dir": str(dir_path),
            "context": context,
            "dockerfile": dockerfile_path,
            "platforms": platforms_value,
            "smoke": "true"
            if rebuild or cfg.get("smokeEveryBuild") is True
            else "false",
        }
        variants = cfg.get("variants")
        if not variants:
            services.append(svc)
            continue
        for variant, build_args in variants.items():
            services.append(
                {
                    **svc,
                    "variant": variant,
                    "key": f"{name}-{variant}",
                    "build_args": "\n".join(
                        f"{arg}={value}" for arg, value in build_args.items()
                    ),
                }
            )

    return services

def platform_runner(platform: str) -> str:
    return PLATFORM_RUNNERS.get(platform, DEFAULT_RUNNER)


def cache_ref(cache_repo: str, key: str, platform: str) -> str:
    return f"{cache_repo}:{key}-{platform.replace('/', '-')}"


def expand_matrix_entries(
    services: Sequence[Dict[str, str]],
    cache_repo: str,
) -> List[Dict[str, str]]:
    entries: List[Dict[str, str]] = []
    for svc in services:
        for platform in (p.strip() for p in svc["platforms"].split(",")):
            if not platform:
                continue
            entry = {
                "name": svc["name"],
                "dir": svc["dir"],
                "context": svc["context"],
                "dockerfile": svc["dockerfile"],
                "platform": platform,
                "slug": platform.replace("/", "-"),
                "runner": platform_runner(platform),
                "cache_ref": cache_ref(cache_repo, svc.get("key", svc["name"]), platform),
                "smoke": svc["smoke"],
            }
            for field in ("variant", "key", "build_args"):
                if field in svc:
                    entry[field] = svc[field]
            entries.append(entry)
    return entries


def variant_values(svc: Dict[str, str], cfg: Dict[str, object]) -> Dict[str, str]:
    return renderer.template_values(
        pathlib.Path(svc["dockerfile"]),
        cfg.get("versionArgs", []),
        svc["build_args"],
    )


def variant_tag_errors(services: Sequence[Dict[str, str]]) -> List[str]:
    errors: List[str] = []
    owners: Dict[Tuple[str, str], str] = {}
    for svc in services:
        if "variant" not in svc:
            continue
        cfg = json.loads(pathlib.Path(svc["dir"], "service.json").read_text())
        values = variant_values(svc, cfg)
        for template in cfg.get("tagTemplates", []):
            tag = renderer.fill_template(template, values)
            owner = owners.setdefault((svc["name"], tag), svc["key"])
            if renderer.UNFILLED.search(tag):
                errors.append(
                    f"{svc['key']}: tag template {template!r} renders {tag!r}, "
                    "which still has unfilled values"
                )
            elif tag == "latest":
                errors.append(
                    f"{svc['key']}: tag template {template!r} renders 'latest', "
                    "which variants must not publish"
                )
            elif owner != svc["key"]:
                errors.append(
                    f"{svc['key']}: tag {tag!r} is also rendered for {owner}"
                )
    return errors


def local_image(name: str, cfg: Dict[str, object], values: Dict[str, str]) -> str:
    return f"localhost/{name}:{renderer.fill_template(cfg['tagTemplates'][0], values)}"


def cluster_test_entries(
    services: Sequence[Dict[str, str]],
    selected_names: Set[str],
    rebuild: bool,
    cache_repo: str,
) -> List[Dict[str, str]]:
    """Raises ValueError for a test that names a variant the service lacks."""
    variants = {
        (svc["name"], svc["variant"]): svc for svc in services if "variant" in svc
    }
    entries: List[Dict[str, str]] = []
    for cfg_path in sorted(pathlib.Path(".").glob("*/service.json")):
        name = cfg_path.parent.name
        cfg = json.loads(cfg_path.read_text())
        if not (rebuild or name in selected_names):
            continue
        for test in cfg.get("clusterTests", []):
            def variant(field: str) -> Dict[str, str]:
                svc = variants.get((name, test[field]))
                if svc is None:
                    raise ValueError(
                        f"{cfg_path}: clusterTests {field} {test[field]!r} "
                        "is not a variant of this service"
                    )
                return svc

            to = variant("toVariant")
            to_values = variant_values(to, cfg)
            script_env = {**to_values, **test.get("env", {})}
            entry = {
                "name": name,
                "dir": to["dir"],
                "context": to["context"],
                "dockerfile": to["dockerfile"],
                "script": test["script"],
                "platform": CLUSTER_TEST_PLATFORM,
                "runner": platform_runner(CLUSTER_TEST_PLATFORM),
                "to_image": local_image(name, cfg, to_values),
                "to_key": to["key"],
                "to_cache_ref": cache_ref(cache_repo, to["key"], CLUSTER_TEST_PLATFORM),
                "to_build_args": to["build_args"],
                "env": "\n".join(f"{k}={v}" for k, v in sorted(script_env.items())),
            }
            if "fromImage" in test:
                ref = test["fromImage"]
                entry["from_pull"] = ref
                entry["from_image"] = "localhost/" + ref.split("@", 1)[0].rsplit("/", 1)[-1]
                entry["title"] = f"{ref.split('@', 1)[0]} to {test['toVariant']}"
            elif "fromVariant" in test:
                source = variant("fromVariant")
                entry["from_image"] = local_image(name, cfg, variant_values(source, cfg))
                entry["from_key"] = source["key"]
                entry["from_cache_ref"] = cache_ref(
                    cache_repo, source["key"], CLUSTER_TEST_PLATFORM
                )
                entry["from_build_args"] = source["build_args"]
                entry["title"] = f"{test['fromVariant']} to {test['toVariant']}"
            else:
                entry["title"] = f"{name} {test['toVariant']}"
            entries.append(entry)
    return entries


def select_services(
    services: Sequence[Dict[str, str]],
    changed_dirs: Iterable[str],
) -> List[Dict[str, str]]:
    changed = set(changed_dirs)
    log(f"Changed top-level dirs: {', '.join(changed) if changed else '(none)'}")

    selected = [
        svc
        for svc in services
        if svc["name"] in changed or svc["dir"].split("/", 1)[0] in changed
    ]

    log(
        f"Selected {len(selected)} services based on changes: "
        f"{', '.join(svc['name'] for svc in selected) or '(none)'}"
    )
    return selected


def write_output(
    matrix: Dict[str, List[Dict[str, str]]],
    merge_matrix: Dict[str, List[Dict[str, str]]],
    has_work: bool,
    cluster_test_matrix: Dict[str, List[Dict[str, str]]],
) -> None:
    output_path = os.environ["GITHUB_OUTPUT"]
    with open(output_path, "a", encoding="utf-8") as fh:
        fh.write(f"matrix={json.dumps(matrix)}\n")
        fh.write(f"merge_matrix={json.dumps(merge_matrix)}\n")
        fh.write(f"has_work={'true' if has_work else 'false'}\n")
        fh.write(f"cluster_test_matrix={json.dumps(cluster_test_matrix)}\n")
        has_cluster_tests = bool(cluster_test_matrix["include"])
        fh.write(f"has_cluster_tests={'true' if has_cluster_tests else 'false'}\n")


def dump(label: str, data: object) -> None:
    log(f"{label}:")
    print(json.dumps(data, indent=2))


def main() -> int:
    event_name = os.environ.get("EVENT_NAME", "")
    rebuild = os.environ.get("REBUILD") == "true"
    cache_repo = os.environ["CACHE_REPO"].lower()
    base = (
        os.environ.get("PR_BASE_SHA")
        if event_name == "pull_request"
        else os.environ.get("BEFORE_SHA")
    )

    log("### Discovering services (*/service.json)")
    all_services = load_services()
    services = load_services(rebuild=True) if rebuild else all_services
    dump("Services with scheduledRebuild" if rebuild else "All services", services)

    if rebuild:
        log("Rebuild requested; selecting every service with scheduledRebuild.")
        selected = services
    elif services:
        log("### Determining changed directories")
        changed_dirs = changed_top_level_dirs(base)
        selected = select_services(services, changed_dirs)
    else:
        log("No services detected; emitting empty matrix.")
        selected = []
    has_work = bool(selected)

    errors = variant_tag_errors(selected)
    if errors:
        for error in errors:
            print(f"Variant tag error: {error}", file=sys.stderr)
        return 1

    tests = cluster_test_entries(
        all_services, {svc["name"] for svc in selected}, rebuild, cache_repo
    )
    tested = {entry["name"] for entry in tests}
    build_matrix = {"include": expand_matrix_entries(selected, cache_repo)}
    merge_matrix = {
        "include": [
            {**svc, "cluster_tested": "true"} if svc["name"] in tested else svc
            for svc in selected
        ]
    }
    cluster_test_matrix = {"include": tests}
    dump("Final build matrix payload", build_matrix)
    dump("Final merge matrix payload", merge_matrix)
    dump("Final cluster test matrix payload", cluster_test_matrix)
    write_output(build_matrix, merge_matrix, has_work, cluster_test_matrix)
    return 0


if __name__ == "__main__":
    sys.exit(main())
