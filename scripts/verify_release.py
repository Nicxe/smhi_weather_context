#!/usr/bin/env python3
"""Verify HACS metadata, release configuration, and artifact reproducibility."""

from __future__ import annotations

import argparse
from base64 import b64decode
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import zipfile

if __package__:
    from .build_release import DOMAIN, RUNTIME_FILES, ZIP_TIME, build_release
else:
    from build_release import DOMAIN, RUNTIME_FILES, ZIP_TIME, build_release

ROOT = Path(__file__).resolve().parents[1]
EXPECTED_ARCHIVE = f"{DOMAIN}.zip"
TEST_VERSION = "0.0.0-local-verification"


def _load_json(path: Path) -> dict[str, object]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as err:
        raise ValueError(f"required file is missing: {path.relative_to(ROOT)}") from err
    if not isinstance(value, dict):
        raise ValueError(f"expected a JSON object in {path.relative_to(ROOT)}")
    return value


def verify_configuration() -> None:
    """Verify HACS, npm, and semantic-release contracts without Git."""
    hacs = _load_json(ROOT / "hacs.json")
    if hacs.get("zip_release") is not True:
        raise ValueError("hacs.json must enable zip_release")
    if hacs.get("filename") != EXPECTED_ARCHIVE:
        raise ValueError(f"hacs.json filename must be {EXPECTED_ARCHIVE}")
    if hacs.get("country") != ["SE"]:
        raise ValueError("hacs.json country must be the single-item list ['SE']")

    package = _load_json(ROOT / "package.json")
    if package.get("private") is not True:
        raise ValueError("release-tooling package must remain private")
    scripts = package.get("scripts")
    if not isinstance(scripts, dict) or not {
        "release:dry-run",
        "verify:release",
        "verify:release:config",
        "verify:release:self-test",
    }.issubset(scripts):
        raise ValueError(
            "package.json is missing required release verification scripts"
        )
    dependencies = package.get("devDependencies")
    if (
        not isinstance(dependencies, dict)
        or dependencies.get("@nicxe/semantic-release-config") != "^1.6.0"
    ):
        raise ValueError("package.json must use @nicxe/semantic-release-config ^1.6.0")

    config_path = ROOT / "release.config.cjs"
    try:
        release_config = config_path.read_text(encoding="utf-8")
    except FileNotFoundError as err:
        raise ValueError("release.config.cjs is missing") from err
    required_fragments = {
        'require("@nicxe/semantic-release-config")',
        'repoSlug: "Nicxe/smhi_weather_context"',
        "notifyIssues: false",
        "scripts/build_release.py",
        "custom_components/smhi_weather_context",
        "--output smhi_weather_context.zip",
        "--version ${nextRelease.version}",
        "--artifact-version ${nextRelease.version}",
        "smhi_weather_context.zip.sha256",
        "smhi_weather_context.zip.spdx.json",
    }
    missing = sorted(
        fragment for fragment in required_fragments if fragment not in release_config
    )
    if missing:
        raise ValueError(f"release.config.cjs is missing required contracts: {missing}")
    if (
        "update-manifest-version" in release_config
        or "@semantic-release/npm" in release_config
    ):
        raise ValueError("release config may not mutate source or publish npm packages")

    wrapper = (ROOT / "release.config.js").read_text(encoding="utf-8")
    if 'require("./release.config.cjs")' not in wrapper:
        raise ValueError("release.config.js must delegate to release.config.cjs")

    print("Static release configuration checks passed")


def _verify_artifact(output: Path, version: str) -> tuple[str, list[str]]:
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    checksum_path = output.with_suffix(output.suffix + ".sha256")
    checksum_line = checksum_path.read_text(encoding="utf-8")
    if checksum_line != f"{digest}  {output.name}\n":
        raise ValueError("SHA-256 sidecar does not match the archive")

    with zipfile.ZipFile(output) as archive:
        infos = archive.infolist()
        names = [info.filename for info in infos]
        if names != sorted(RUNTIME_FILES):
            raise ValueError(
                "archive must contain exactly the approved runtime files in order"
            )
        checksums = {}
        for info in infos:
            content = archive.read(info)
            checksums[info.filename] = {
                "SHA256": hashlib.sha256(content).hexdigest(),
                "SHA1": hashlib.sha1(content).hexdigest(),
            }
            if info.date_time != ZIP_TIME:
                raise ValueError(
                    f"archive timestamp is not normalized: {info.filename}"
                )
            if info.filename.endswith(".py"):
                compile(content, info.filename, "exec")

        manifest = json.loads(archive.read("manifest.json"))
        if manifest.get("domain") != DOMAIN:
            raise ValueError("archived manifest has the wrong domain")
        if manifest.get("version") != version:
            raise ValueError("archived manifest has the wrong release version")

    sbom_path = output.with_suffix(output.suffix + ".spdx.json")
    sbom = json.loads(sbom_path.read_text(encoding="utf-8"))
    if sbom.get("spdxVersion") != "SPDX-2.3":
        raise ValueError("SBOM is not SPDX 2.3")
    if len(sbom.get("files", [])) != len(names):
        raise ValueError("SBOM file inventory does not match the archive")
    file_hashes = sorted(values["SHA1"] for values in checksums.values())
    for item in sbom["files"]:
        actual = {
            value["algorithm"]: value["checksumValue"] for value in item["checksums"]
        }
        if len(item["checksums"]) != 2 or actual != checksums.pop(
            item["fileName"], None
        ):
            raise ValueError("SBOM file name or checksums do not match the archive")
    packages = sbom.get("packages", [])
    if (
        len(packages) != 1
        or packages[0].get("name") != DOMAIN
        or packages[0].get("versionInfo") != version
    ):
        raise ValueError("SBOM package does not match the integration and version")
    expected_code = hashlib.sha1("".join(file_hashes).encode()).hexdigest()
    if (
        packages[0]
        .get("packageVerificationCode", {})
        .get("packageVerificationCodeValue")
        != expected_code
    ):
        raise ValueError("SBOM package verification code does not match the archive")
    return digest, names


def verify_component(component: Path) -> None:
    """Build twice outside the repository and prove byte-for-byte equivalence."""
    manifest_path = component / "manifest.json"
    try:
        manifest_before = manifest_path.read_bytes()
    except FileNotFoundError as err:
        raise ValueError(
            "custom_components/smhi_weather_context/manifest.json is not present; "
            "run --self-test now and rerun the full verifier after the manifest is created"
        ) from err

    with TemporaryDirectory(prefix="smhi-weather-context-release-") as directory:
        root = Path(directory)
        first = root / "first" / EXPECTED_ARCHIVE
        second = root / "second" / EXPECTED_ARCHIVE
        first.parent.mkdir()
        second.parent.mkdir()
        build_release(component, first, TEST_VERSION)
        build_release(component, second, TEST_VERSION)
        first_digest, names = _verify_artifact(first, TEST_VERSION)
        second_digest, _ = _verify_artifact(second, TEST_VERSION)
        if first_digest != second_digest or any(
            path.read_bytes() != (second.parent / path.name).read_bytes()
            for path in first.parent.iterdir()
        ):
            raise ValueError("two clean release builds are not byte-identical")

    if manifest_path.read_bytes() != manifest_before:
        raise ValueError("release verification modified the source manifest")
    print(
        f"Release artifact is deterministic: {len(names)} files, SHA-256 {first_digest}"
    )
    print("Source manifest remained byte-identical")


def run_self_test() -> None:
    """Exercise the real builder in a disposable component fixture."""
    with TemporaryDirectory(
        prefix="smhi-weather-context-builder-self-test-"
    ) as directory:
        root = Path(directory)
        component = root / "custom_components" / DOMAIN
        for name in RUNTIME_FILES:
            path = component / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.suffix == ".py":
                path.write_text('"""Synthetic fixture."""\n', encoding="utf-8")
            elif path.suffix == ".png":
                # Standalone one-pixel fixture. Hassfest checks the real brand assets.
                path.write_bytes(
                    b64decode(
                        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
                        "+A8AAQUBAScY42YAAAAASUVORK5CYII="
                    )
                )
            elif path.suffix == ".json":
                path.write_text("{}\n", encoding="utf-8")
        (component / "manifest.json").write_text(
            json.dumps(
                {
                    "domain": DOMAIN,
                    "name": "SMHI Väderperspektiv",
                    "version": "0.0.0",
                },
                indent=2,
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        verify_component(component)
    print("Disposable builder self-test passed")


def main() -> int:
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--config-only", action="store_true")
    mode.add_argument("--self-test", action="store_true")
    mode.add_argument(
        "--artifact-version", help="Verify an existing release ZIP and its sidecars"
    )
    args = parser.parse_args()

    verify_configuration()
    if args.config_only:
        return 0
    if args.artifact_version:
        digest, files = _verify_artifact(Path(EXPECTED_ARCHIVE), args.artifact_version)
        print(
            f"Verified {len(files)} release files and both sidecars, SHA-256 {digest}"
        )
        return 0
    if args.self_test:
        run_self_test()
        return 0
    verify_component(ROOT / "custom_components" / DOMAIN)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
