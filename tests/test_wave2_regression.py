from http import HTTPStatus

if __package__:
    from .test_rocko_code_ide import BackendTestBase, ide_main, ide_workspace
else:
    from test_rocko_code_ide import BackendTestBase, ide_main, ide_workspace


class TestWriteRegression(BackendTestBase):
    def setUp(self):
        super().setUp()
        self.open_default_workspace()

    def write(self, path, **options):
        return ide_main.invoke(
            "file_write", {"rel_path": path, "content": "new", **options},
            {"db_path": self.data_dir / "ide.db"},
        )

    def test_host_conflict_status(self):
        root, write = self.workspace_dir, self.write
        assert ide_workspace.IdeError("file.conflict", "stale").to_response()["error"]["status"] == HTTPStatus.CONFLICT
        old = write("file", content="old")
        current = write("file", expected_sha256=old["content_sha256"])
        result = write("file", content="lost", expected_sha256=old["content_sha256"])
        assert not result["ok"]
        error = result["error"]
        assert error["status"] == HTTPStatus.CONFLICT
        assert error["code"] == "file.conflict"
        assert error["current_sha256"] == current["content_sha256"]
        assert (root / "file").read_text() == "new"

    def test_nested_write_requires_opt_in(self):
        root, write = self.workspace_dir, self.write
        path = "a/b/c.txt"
        assert write(path)["error"]["code"] == "file.parent_missing"
        assert write(path, create_parents="true")["error"]["status"] == 400
        assert write(path, create_parents=True, expected_sha256="0" * 64)["error"]["status"] == 409
        assert not (root / "a").exists()
        first = write(path, create_parents=True)
        assert first["created"]
        assert (root / path).read_text() == "new"
        assert write(path, create_parents=True, expected_sha256=first["content_sha256"])["ok"]

    def test_invalid_paths_leave_no_parents(self):
        root = self.workspace_dir
        for path in (
            "../escape", "/absolute", "new/../../escape", "new/D:/file", "new/.GiT/file",
            "new/cli-sign-in.json/file", "new/" + "x" * 256, "a/" * 33 + "file",
        ):
            with self.subTest(path=path):
                result = self.write(path, create_parents=True)
                self.assertIn(result["error"]["status"], (400, 403))
                self.assertFalse(list(root.iterdir()))
                self.assertFalse((root.parent / "escape").exists())
        self.assertTrue(self.write("a/" * 32 + "file", create_parents=True)["ok"])

    def test_replaced_root(self):
        other = self.allowed_root / "other"
        self.workspace_dir.rename(other)
        self.workspace_dir.symlink_to(other, target_is_directory=True)
        result = self.write("new/file", create_parents=True)
        self.assertEqual(result["error"]["status"], 403)
        self.assertFalse((other / "new").exists())

    def test_inside_links(self):
        self.check_links(self.workspace_dir)

    def test_outside_links(self):
        self.check_links(self.outside_root)

    def check_links(self, base):
        root, write = self.workspace_dir, self.write
        dest = base / "dest"
        dest.mkdir()
        (dest / "file").write_text("old")
        (root / "alias").symlink_to(dest, target_is_directory=True)
        (root / "leaf").symlink_to(dest / "file")
        (root / "dangling").symlink_to(dest / "missing")
        for path in ("alias/sub/file", "alias/file", "leaf", "dangling"):
            assert write(path, create_parents=True)["error"]["status"] == 403
        assert list(dest.iterdir()) == [dest / "file"]
        assert (dest / "file").read_text() == "old"
