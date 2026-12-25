"""Mechanical publication-safety checks for the public candidate tree."""

from __future__ import annotations

from pathlib import Path
import re
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).parents[1].resolve()
FORBIDDEN_MARKERS = ("Personal-Info", "personal-info", "BEGIN PRIVATE KEY", "Authorization: Bearer")
CREDENTIAL_RE = re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY|Authorization: Bearer")
CREDENTIAL_DIRECTORIES = (".github", "docs", "examples", "schemas", "src", "templates", "tests")
WRITE_PERMISSION_RE = re.compile(r"""(?m):\s*["']?write(-all)?["']?\s*([,}#]|$)""")
ACTION_RE = re.compile(r"""
    (?: ^[ \t]*(?:-[ \t]+)? | [{,][ \t]* )
    (?P<key>uses|"uses"|'uses')[ \t]*:[ \t]*
    (?P<reference>"[^"\n]*"|'[^'\n]*'|[^\s,\]}]+)?
    | "(?:\\.|[^"\\\n])*" | '(?:''|[^'\n])*' | (?<!\S)\#[^\n]*
    """, re.MULTILINE | re.VERBOSE)
ACTION_PIN_RE = re.compile(r"\./\S+|[^@\s]+@[0-9a-f]{40}|docker://[^@\s]+@sha256:[0-9a-f]{64}")


def _assert_scan_path(path: Path) -> None:
    for component in (path, *path.parents):
        if component.is_symlink():
            raise AssertionError(f"{component}: symlinked scan input")


def _scan_bytes(path: Path) -> bytes:
    _assert_scan_path(path)
    return path.read_bytes()


def _scan_workflow(path: Path) -> None:
    text = _scan_bytes(path).decode("utf-8")
    if not re.search(r"(?m)^permissions:", text):
        raise AssertionError(f"{path}: missing workflow permissions")
    if WRITE_PERMISSION_RE.search(text):
        raise AssertionError(f"{path}: workflow write permissions")
    if re.search(r"\bsecrets\s*[.:\[]", text):
        raise AssertionError(f"{path}: workflow secrets reference")
    for match in ACTION_RE.finditer(text):
        if match["key"] is not None:
            reference = (match["reference"] or "").strip("\"'")
            if ACTION_PIN_RE.fullmatch(reference) is None:
                raise AssertionError(f"{path}: unpinned action")


class PublicationSafetyTests(unittest.TestCase):
    def test_public_sources_and_workflow_have_no_private_fetch_or_secret_use(self) -> None:
        paths = [
            *ROOT.joinpath("src").rglob("*.py"),
            *ROOT.joinpath("src/prompt_generator/schemas").rglob("*.json"),
            *ROOT.joinpath("schemas").rglob("*.json"),
            *ROOT.joinpath("src/prompt_generator/templates").rglob("*.md"),
            *ROOT.joinpath("templates").rglob("*.md"),
            *ROOT.joinpath("examples").rglob("*.json"),
            *ROOT.joinpath(".github/workflows").glob("*.y*ml"),
            ROOT / "docs/security.md",
            ROOT / "docs/migration.md",
            ROOT / "README.md",
            ROOT / "pyproject.toml",
        ]
        for path in paths:
            text = _scan_bytes(path).decode("utf-8")
            if any(marker in text for marker in FORBIDDEN_MARKERS):
                self.fail(f"{path}: prohibited publication marker")

    def test_listed_directories_and_top_level_documents_have_no_credential_material(self) -> None:
        paths = [path for path in ROOT.iterdir() if path.suffix in {".md", ".toml"}]
        for name in CREDENTIAL_DIRECTORIES:
            directory = ROOT / name
            _assert_scan_path(directory)
            found = []
            for path in directory.rglob("*"):
                if "__pycache__" in path.parts:
                    continue
                _assert_scan_path(path)
                if path.is_file():
                    found.append(path)
            self.assertTrue(found, msg=name)
            paths.extend(found)
        for path in paths:
            if path != ROOT / "tests" / Path(__file__).name and CREDENTIAL_RE.search(_scan_bytes(path)):
                self.fail(f"{path}: credential marker")

    def test_ci_is_public_read_only_and_pinned(self) -> None:
        path = ROOT / ".github/workflows/ci.yml"
        text = _scan_bytes(path).decode("utf-8")
        required = {
            "runner": "runs-on: ubuntu-latest",
            "read permissions": "contents: read",
            "checkout pin": "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
            "setup pin": "astral-sh/setup-uv@20cfd1bf945f4377ade1205e4dbc17946fc9a30d",
            "uv version": 'version: "0.12.5"',
            "Python version": 'python-version: "3.13"',
            "test runtime": "uv run --python 3.13 python",
            "wheel smoke runtime": "uv venv --python 3.13",
            "wheel smoke install": "uv pip install --python",
            "wheel smoke directory": "(cd / &&",
        }
        for category, setting in required.items():
            if setting not in text:
                self.fail(f"{path}: missing {category}")
        if any(marker in text for marker in ("uv run --isolated", "Personal-Info", "secrets.")):
            self.fail(f"{path}: prohibited CI setting")

    def test_every_workflow_is_read_only_pinned_and_free_of_secrets(self) -> None:
        directory = ROOT / ".github/workflows"
        _assert_scan_path(directory)
        for path in directory.glob("*.y*ml"):
            _scan_workflow(path)

    def test_workflow_scan_recognizes_quoted_keys_and_ignores_step_text(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            path = root / ".github/workflows/example.yml"
            path.parent.mkdir(parents=True)
            header = "permissions:\n  contents: read\njobs:\n  test:\n    steps:\n"
            with mock.patch(f"{__name__}.ROOT", root):
                for key in ('"uses"', "'uses'"):
                    with self.subTest(key=key):
                        path.write_text(f"{header}      - {key}: actions/checkout@main\n", encoding="utf-8")
                        with self.assertRaisesRegex(AssertionError, "unpinned action"):
                            self.test_every_workflow_is_read_only_pinned_and_free_of_secrets()
                path.write_text(f'{header}      - name: "Build uses: cache"\n        run: echo sample\n', encoding="utf-8")
                self.test_every_workflow_is_read_only_pinned_and_free_of_secrets()

    def test_publication_failure_reports_only_path_and_category(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "docs").mkdir()
            for relative in ("docs/security.md", "docs/migration.md", "pyproject.toml"):
                (root / relative).touch()
            path = root / "README.md"
            path.write_text("Authorization: " + "Bearer synthetic-redaction-canary", encoding="utf-8")
            with mock.patch(f"{__name__}.ROOT", root), self.assertRaises(AssertionError) as caught:
                self.test_public_sources_and_workflow_have_no_private_fetch_or_secret_use()
            self.assertIn(str(path), str(caught.exception))
            self.assertNotIn("synthetic-redaction-canary", str(caught.exception))
            self.assertIn("prohibited publication marker", str(caught.exception))

    def test_workflow_hash_inside_a_flow_label_does_not_hide_an_action(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory).resolve() / "workflow.yml"
            header = "permissions:\n  contents: read\njobs:\n  test:\n    steps:\n"
            for entry in (
                "{name: PR#1, uses: actions/checkout@main}",
                '{name: PR#12, "uses": actions/checkout@main}',
            ):
                with self.subTest(entry=entry):
                    path.write_text(f"{header}      - {entry}\n", encoding="utf-8")
                    with self.assertRaisesRegex(AssertionError, "unpinned action"):
                        _scan_workflow(path)
            path.write_text(
                f'{header}      - {{name: "PR #12", uses: actions/checkout@{"a" * 40}}}'
                " # , uses: actions/checkout@main\n",
                encoding="utf-8",
            )
            _scan_workflow(path)

    def test_workflow_scan_refuses_links(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            path = root / ".github/workflows/example.yml"
            path.parent.mkdir(parents=True)
            workflow = root / "workflow.yml"
            workflow.write_text("permissions: {}\n", encoding="utf-8")
            path.symlink_to(workflow)
            with mock.patch(f"{__name__}.ROOT", root), self.assertRaisesRegex(AssertionError, "symlinked scan input"):
                self.test_every_workflow_is_read_only_pinned_and_free_of_secrets()


if __name__ == "__main__":
    unittest.main()
