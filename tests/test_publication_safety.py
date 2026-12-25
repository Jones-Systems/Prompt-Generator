"""Mechanical publication-safety checks for the public candidate tree."""

from __future__ import annotations

from pathlib import Path
import re
import unittest


ROOT = Path(__file__).parents[1]
FORBIDDEN_MARKERS = ("Personal-Info", "personal-info", "BEGIN PRIVATE KEY", "Authorization: Bearer")
CREDENTIAL_RE = re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY|Authorization: Bearer")
CREDENTIAL_DIRECTORIES = (".github", "docs", "examples", "schemas", "src", "templates", "tests")
WRITE_PERMISSION_RE = re.compile(r"""(?m):\s*["']?write(-all)?["']?\s*([,}#]|$)""")
ACTION_RE = re.compile(r"""\buses:\s*["']?([^\s"']+)""")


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
            text = path.read_text(encoding="utf-8")
            for marker in FORBIDDEN_MARKERS:
                self.assertNotIn(marker, text, msg=str(path))

    def test_listed_directories_and_top_level_documents_have_no_credential_material(self) -> None:
        paths = [path for path in ROOT.iterdir() if path.suffix in {".md", ".toml"}]
        for name in CREDENTIAL_DIRECTORIES:
            found = [path for path in ROOT.joinpath(name).rglob("*") if path.is_file() and "__pycache__" not in path.parts]
            self.assertTrue(found, msg=name)
            paths.extend(found)
        for path in paths:
            if path != Path(__file__):
                self.assertIsNone(CREDENTIAL_RE.search(path.read_bytes()), msg=str(path))

    def test_ci_is_public_read_only_and_pinned(self) -> None:
        workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        self.assertIn("runs-on: ubuntu-latest", workflow)
        self.assertIn("contents: read", workflow)
        self.assertIn("actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1", workflow)
        self.assertIn("astral-sh/setup-uv@20cfd1bf945f4377ade1205e4dbc17946fc9a30d", workflow)
        self.assertIn("version: \"0.12.5\"", workflow)
        self.assertIn("python-version: \"3.13\"", workflow)
        self.assertIn("uv run --python 3.13 python", workflow)
        self.assertIn("uv venv --python 3.13", workflow)
        self.assertIn("uv pip install --python", workflow)
        self.assertIn("(cd / &&", workflow)
        self.assertNotIn("uv run --isolated", workflow)
        self.assertNotIn("Personal-Info", workflow)
        self.assertNotIn("secrets.", workflow)

    def test_every_workflow_is_read_only_pinned_and_free_of_secrets(self) -> None:
        for path in ROOT.joinpath(".github/workflows").glob("*.y*ml"):
            text = path.read_text(encoding="utf-8")
            self.assertRegex(text, r"(?m)^permissions:", msg=str(path))
            self.assertNotRegex(text, WRITE_PERMISSION_RE, msg=str(path))
            self.assertNotRegex(text, r"\bsecrets\s*[.:\[]", msg=str(path))
            for reference in ACTION_RE.findall(text):
                self.assertRegex(reference, r"^\./|@[0-9a-f]{40}$|^docker://.+@sha256:[0-9a-f]{64}$", msg=str(path))


if __name__ == "__main__":
    unittest.main()
