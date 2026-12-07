"""Exercise the AUR install recipe without installing or downloading packages."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]


def git(checkout, *arguments):
    """Run Git against an isolated packaging test repository."""
    return subprocess.check_output(
        ["git", "-C", str(checkout), *arguments], text=True
    ).strip()


def package_version(sources):
    """Evaluate the real pkgver function against the supplied source tree."""
    return subprocess.check_output(
        [
            "bash", "-e", "-c", 'source "$1"\nsrcdir=$2\npkgver',
            "chatgtk-version-test", str(REPOSITORY / "PKGBUILD"), str(sources),
        ],
        text=True,
    ).strip()


@pytest.fixture
def git_sources(tmp_path):
    checkout = tmp_path / "ChatGTK"
    checkout.mkdir()
    git(checkout, "init", "--quiet")
    git(checkout, "config", "user.name", "Packaging Test")
    git(checkout, "config", "user.email", "packaging@example.invalid")
    git(checkout, "config", "commit.gpgsign", "false")
    git(checkout, "config", "tag.gpgsign", "false")
    git(checkout, "config", "core.abbrev", "7")
    git(checkout, "commit", "--quiet", "--allow-empty", "-m", "Initial revision")
    return tmp_path


def test_pkgver_ignores_newer_windows_tags(git_sources):
    checkout = git_sources / "ChatGTK"
    git(checkout, "tag", "v0.2")
    initial = package_version(git_sources)
    assert initial == f"0.2.0.g{git(checkout, 'rev-parse', '--short', 'HEAD')}"

    git(checkout, "commit", "--quiet", "--allow-empty", "-m", "Windows release")
    git(checkout, "tag", "0.1_windows")
    git(checkout, "commit", "--quiet", "--allow-empty", "-m", "Latest code")

    # Confirm this history would trigger the reported regression.
    assert git(checkout, "describe", "--tags", "--long").startswith("0.1_windows-")
    latest = package_version(git_sources)
    assert latest == f"0.2.2.g{git(checkout, 'rev-parse', '--short', 'HEAD')}"
    if shutil.which("vercmp"):
        assert int(subprocess.check_output(["vercmp", latest, initial], text=True)) > 0


@pytest.mark.parametrize("windows_tag", [False, True])
def test_pkgver_falls_back_without_release_tags(git_sources, windows_tag):
    checkout = git_sources / "ChatGTK"
    if windows_tag:
        git(checkout, "tag", "0.1_windows")
    assert package_version(git_sources) == (
        f"0.0.0.r1.g{git(checkout, 'rev-parse', '--short', 'HEAD')}"
    )


@pytest.mark.skipif(not shutil.which("makepkg"), reason="requires Arch makepkg")
def test_srcinfo_matches_pkgbuild():
    generated = subprocess.check_output(
        ["makepkg", "--printsrcinfo"], cwd=REPOSITORY, text=True
    )
    assert generated == (REPOSITORY / ".SRCINFO").read_text()


@pytest.mark.skipif(
    not shutil.which("makepkg") or os.geteuid() == 0,
    reason="requires Arch makepkg running as a regular user",
)
def test_makepkg_updates_to_latest_git_commit(git_sources, tmp_path):
    checkout = git_sources / "ChatGTK"
    git(checkout, "tag", "v0.2")
    build = tmp_path / "build"
    build.mkdir()
    recipe = (REPOSITORY / "PKGBUILD").read_text()
    assert 'source=("git+$url.git")' in recipe
    recipe = recipe.replace(
        'source=("git+$url.git")',
        f'source=("ChatGTK::git+{checkout.as_uri()}")',
    )
    (build / "PKGBUILD").write_text(recipe)
    environment = {**os.environ, "SRCDEST": str(build), "BUILDDIR": str(build)}

    def extract():
        subprocess.run(
            ["makepkg", "--nobuild", "--nodeps", "--noconfirm"],
            cwd=build, env=environment, check=True, capture_output=True, text=True,
        )

    extract()
    extracted = build / "src" / "ChatGTK"
    previous = git(extracted, "rev-parse", "HEAD")
    (checkout / "src").mkdir()
    (checkout / "src/new_module.py").write_text("LATEST_CODE = True\n")
    git(checkout, "add", "src/new_module.py")
    git(checkout, "commit", "--quiet", "-m", "New upstream code")
    git(checkout, "tag", "0.1_windows")
    extract()
    assert git(extracted, "rev-parse", "HEAD") == git(checkout, "rev-parse", "HEAD")
    assert git(extracted, "rev-parse", "HEAD") != previous
    assert (extracted / "src/new_module.py").read_text() == "LATEST_CODE = True\n"
    assert package_version(build / "src").startswith("0.2.1.g")


@pytest.fixture(scope="module")
def staged_package(tmp_path_factory):
    build = tmp_path_factory.mktemp("aur-package")
    sources = build / "sources"
    destination = build / "package"
    sources.mkdir()
    destination.mkdir()
    (sources / "ChatGTK").symlink_to(REPOSITORY, target_is_directory=True)
    subprocess.run(
        [
            "bash",
            "-e",
            "-c",
            'source "$1"\nsrcdir=$2\npkgdir=$3\npackage',
            "chatgtk-packaging-test",
            str(REPOSITORY / "PKGBUILD"),
            str(sources),
            str(destination),
        ],
        cwd=build,
        check=True,
        capture_output=True,
        text=True,
    )
    return destination / "usr" / "lib" / "chatgtk_client"


def test_package_includes_all_runtime_python_modules(staged_package):
    expected = {
        Path(path).relative_to("src")
        for path in git(REPOSITORY, "ls-files", "-z", "--", "src/*.py").split("\0")
        if path
    }
    installed = {
        path.relative_to(staged_package) for path in staged_package.rglob("*.py")
    }
    assert expected == installed, (
        f"Missing packaged modules: {sorted(expected - installed)}"
    )


def test_package_includes_all_bundled_assets(staged_package):
    expected = {
        Path(path).relative_to("src")
        for path in git(
            REPOSITORY, "ls-files", "-z", "--", "src/*.png", "src/*.wav"
        ).split("\0")
        if path
    }
    assert expected
    installed = {
        path.relative_to(staged_package)
        for path in staged_package.rglob("*")
        if path.is_file() and path.suffix in {".png", ".wav"}
    }
    assert installed == expected
    for relative in expected:
        assert (staged_package / relative).read_bytes() == (
            REPOSITORY / "src" / relative
        ).read_bytes()


def test_packaged_application_imports_without_checkout_on_python_path(staged_package):
    environment = {
        **os.environ,
        "PYTHONPATH": str(staged_package),
        "PYTHONDONTWRITEBYTECODE": "1",
        "CHATGTK_DATA_DIR": str(staged_package.parent / "test-data"),
    }
    subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import importlib, pathlib, sys\n"
                "root = pathlib.Path(sys.argv[1]).resolve()\n"
                "for name in ('config', 'model_cards.grok', 'services.streaming_service', "
                "'ui.reasoning_view', 'ChatGTK'):\n"
                "    module = importlib.import_module(name)\n"
                "    assert pathlib.Path(module.__file__).resolve().is_relative_to(root), name\n"
            ),
            str(staged_package),
        ],
        cwd=staged_package.parent,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    )
