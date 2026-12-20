import codecs
import io
import os
import stat
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import convert_h1_to_h2 as converter


class FenceTests(unittest.TestCase):
    def test_closer_must_match_marker_length_and_trailing_whitespace(self):
        for opening in ("````python", "~~~~example `code`"):
            marker = opening[0]
            block = "\n".join([
                "   " + opening,
                marker * 3, "# short",
                "~~~~" if marker == "`" else "````", "# wrong marker",
                marker * 4 + " text", "# trailing text",
                "    " + marker * 4, "# indented",
                "  " + marker * 5 + " \t", "",
            ])
            with self.subTest(opening=opening):
                self.assertEqual(converter.convert_h1_to_h2(block + "# title"),
                                 (block + "## title", 1))

    def test_inline_span_and_indented_code_do_not_open_fences(self):
        for line in ("```inline```", "    ~~~", "```python `"):
            with self.subTest(line=line):
                self.assertEqual(converter.convert_h1_to_h2(line + "\n# title"),
                                 (line + "\n## title", 1))

    def test_unclosed_fence_protects_remainder(self):
        text = "~~~\n# comment\n"
        self.assertEqual(converter.convert_h1_to_h2(text), (text, 0))


class VaultTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.note = self.root / "note.md"
        self.note.write_bytes(b"# title\n")

    def cli(self, *flags):
        self.output = io.StringIO()
        with patch("sys.argv", ["convert", str(self.root), *flags]), \
                redirect_stdout(self.output), redirect_stderr(self.output):
            return converter.main()

    def test_preview_creates_no_files(self):
        for flags in ((), ("--dry-run",)):
            self.assertEqual(self.cli(*flags), 0)
            self.assertEqual(self.note.read_bytes(), b"# title\n")
            self.assertEqual(list(self.root.iterdir()), [self.note])

    def test_conflicting_flags_rejected_before_writing(self):
        for pair in (("--write", "--dry-run"), ("--backup", "--no-backup")):
            for args in (pair, pair[::-1]):
                with self.subTest(args=args):
                    with self.assertRaises(SystemExit) as error:
                        self.cli(*args)
                    self.assertEqual(error.exception.code, 2)
                    self.assertEqual(self.note.read_bytes(), b"# title\n")

    def test_second_write_leaves_backups_alone(self):
        self.assertEqual(self.cli("--write"), 0)
        backup, = (self.root / "_backups").glob("*.md")
        self.assertEqual(self.cli("--write"), 0)
        self.assertEqual(self.note.read_bytes(), b"## title\n")
        self.assertEqual(backup.read_bytes(), b"# title\n")
        self.assertFalse((self.root / "_backups" / "_backups").exists())

    def test_backup_collision_leaves_both_files_intact(self):
        with patch.object(converter, "datetime") as clock:
            clock.now.return_value.strftime.return_value = "20260101_000000"
            self.assertEqual(self.cli("--write"), 0)
            self.note.write_bytes(b"# another title")
            self.assertEqual(self.cli("--write"), 1)
        backup, = (self.root / "_backups").glob("*.md")
        self.assertEqual(backup.read_bytes(), b"# title\n")
        self.assertEqual(self.note.read_bytes(), b"# another title")

    def test_nested_note_and_excluded_directory(self):
        folder = self.root / "notes"
        folder.mkdir()
        nested = folder / "note.md"
        nested.write_bytes(b"# first\r## second\n#tag\r\n   # last")
        self.assertEqual(self.cli("--write", "--exclude", "notes"), 0)
        original = b"# first\r## second\n#tag\r\n   # last"
        self.assertEqual(nested.read_bytes(), original)
        self.assertEqual(self.cli("--write"), 0)
        self.assertEqual(nested.read_bytes(), b"## first\r## second\n#tag\r\n   ## last")
        backup, = (self.root / "_backups" / "notes").glob("*.md")
        self.assertEqual(backup.read_bytes(), original)

    def test_preserve_bom_frontmatter_and_line_endings(self):
        for prefix in (b"", codecs.BOM_UTF8):
            for header in (b"", b"---\r\n# comment\r\n---\r\n"):
                with self.subTest(prefix=prefix, header=header):
                    self.note.write_bytes(prefix + header + b"# first\r\n# last")
                    self.assertEqual(self.cli("--write", "--no-backup"), 0)
                    self.assertEqual(self.note.read_bytes(),
                                     prefix + header + b"## first\r\n## last")
                    self.assertFalse((self.root / "_backups").exists())

    def test_invalid_utf8_is_reported_and_untouched(self):
        self.note.write_bytes(b"# caf\xe9")
        self.assertEqual(self.cli("--write"), 1)
        self.assertIn("UTF-8", self.output.getvalue())
        self.assertEqual(self.note.read_bytes(), b"# caf\xe9")
        self.assertFalse((self.root / "_backups").exists())

    @unittest.skipUnless(os.name == "posix", "POSIX mode bits")
    def test_preserve_mode(self):
        self.note.chmod(0o640)
        self.assertEqual(self.cli("--write"), 0)
        self.assertEqual(stat.S_IMODE(self.note.stat().st_mode), 0o640)

    def test_skip_symbolic_links(self):
        target = self.root / "target.txt"
        target.write_bytes(b"# original\n")
        link = self.root / "link.md"
        try:
            link.symlink_to(target)
        except OSError as error:
            if getattr(error, "winerror", None) == 1314:
                self.skipTest("missing Windows symlink privilege")
            raise
        self.assertEqual(self.cli("--write"), 0)
        self.assertTrue(link.is_symlink())
        self.assertEqual(target.read_bytes(), b"# original\n")

    def test_walk_failure_sets_exit_status(self):
        with patch("os.scandir", side_effect=PermissionError("cannot read folder")):
            self.assertEqual(self.cli(), 1)
        self.assertIn("cannot read folder", self.output.getvalue())
