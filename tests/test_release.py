"""Exercise the distribution contract using a disposable component copy."""

import json
from pathlib import Path
import shutil
import zipfile

import pytest

from scripts.build_release import DOMAIN, build_release
from scripts.verify_release import _verify_artifact

VERSION = "1.0.1-local.5"


@pytest.fixture
def component(tmp_path: Path) -> Path:
    """Keep package tests independent of working-tree caches and local settings."""
    source = Path(__file__).resolve().parents[1] / "custom_components" / DOMAIN
    return shutil.copytree(
        source,
        tmp_path / DOMAIN,
        ignore=shutil.ignore_patterns("__pycache__", ".DS_Store"),
    )


@pytest.mark.parametrize(
    "required",
    ["brand/icon.png", "brand/icon@2x.png", "translations/sv.json", "history.py"],
)
def test_missing_runtime_file(component: Path, tmp_path: Path, required: str) -> None:
    """A broken installation must not reach users."""
    (component / required).unlink()
    with pytest.raises(ValueError, match="missing"):
        build_release(component, tmp_path / "test.zip", VERSION)


def test_only_runtime_files(component: Path, tmp_path: Path) -> None:
    """Do not ship legacy icons or unrelated local settings."""
    manifest = (component / "manifest.json").read_bytes()
    for name in (
        "icon.png",
        "notes.json",
        "translations/.local.json",
        "config.yaml",
        "brand/tmp.png",
    ):
        (component / name).write_bytes(b"{}")
    output = tmp_path / "test.zip"
    build_release(component, output, VERSION)
    with zipfile.ZipFile(output) as archive:
        expected = {p.name for p in component.glob("*.py")} | {
            "manifest.json",
            "translations/en.json",
            "translations/sv.json",
            "brand/icon.png",
            "brand/icon@2x.png",
        }
        assert archive.namelist() == sorted(expected)
        assert json.loads(archive.read("manifest.json")) == {
            **json.loads(manifest),
            "version": VERSION,
        }
        for name in expected - {"manifest.json"}:
            assert archive.read(name) == (component / name).read_bytes()
    assert (component / "manifest.json").read_bytes() == manifest


def test_refuse_symlink(component: Path, tmp_path: Path) -> None:
    """Never include files reached through a link."""
    (component / "other.py").symlink_to(component / "sensor.py")
    with pytest.raises(ValueError, match="symlink"):
        build_release(component, tmp_path / "test.zip", VERSION)


def test_unlisted_module(component: Path, tmp_path: Path) -> None:
    """Prevent accidentally excluding new Python dependencies from the ZIP."""
    (component / "future.py").touch()
    with pytest.raises(ValueError, match="unlisted Python module"):
        build_release(component, tmp_path / "test.zip", VERSION)


def test_wrong_release_version_or_corrupt_zip(component: Path, tmp_path: Path) -> None:
    """The ZIP and checksum must belong to this version."""
    output = tmp_path / "test.zip"
    build_release(component, output, VERSION)
    with pytest.raises(ValueError, match="wrong release version"):
        _verify_artifact(output, "1.0.0")
    output.write_bytes(output.read_bytes()[:-1])
    with pytest.raises(ValueError, match="SHA-256"):
        _verify_artifact(output, VERSION)


@pytest.mark.parametrize(
    "invalid", ["fileName", "checksums", "versionInfo", "packageVerificationCode"]
)
def test_reject_invalid_inventory(
    component: Path, tmp_path: Path, invalid: str
) -> None:
    """A matching file count alone cannot establish that the SBOM is current."""
    output = tmp_path / "test.zip"
    build_release(component, output, VERSION)
    _verify_artifact(output, VERSION)
    path = output.with_suffix(".zip.spdx.json")
    data = json.loads(path.read_bytes())
    if invalid == "fileName":
        data["files"][0]["fileName"] = "unexpected.py"
    elif invalid == "checksums":
        data["files"][0]["checksums"][0]["checksumValue"] = "0" * 64
    elif invalid == "versionInfo":
        data["packages"][0]["versionInfo"] = "1.0.0"
    else:
        data["packages"][0]["packageVerificationCode"][
            "packageVerificationCodeValue"
        ] = "0" * 40
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="SBOM"):
        _verify_artifact(output, VERSION)
