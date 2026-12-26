import os
import shutil
import tempfile
import unittest

from tests import testutil  # noqa: F401

vw_decrypt = testutil.load_vw_decrypt()


class DecryptHelperTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="vw-decrypt-test-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_read_key_file_export_format_and_plain(self):
        export = os.path.join(self.tmp, "vw-backup-recovery-key.txt")
        with open(export, "w", encoding="utf-8") as f:
            f.write(
                "Vaultwarden backup recovery key\n"
                "===============================\n"
                "Created: 2026-01-01 00:00:00 UTC\n"
                "Format: Vaultwarden full/db backup\n\n"
                "Recovery key (keep this file offline and private):\n"
                "Ab Cd-Ef_123\n\n"
                "Decrypt without the admin console:\n"
                "  vw-decrypt decrypt x -o y\n"
            )
        self.assertEqual(vw_decrypt.read_key_file(export), "Ab Cd-Ef_123")

        plain = os.path.join(self.tmp, "key.txt")
        with open(plain, "w", encoding="utf-8") as f:
            f.write("plain-key-123\n")
        self.assertEqual(vw_decrypt.read_key_file(plain), "plain-key-123")

        bad = os.path.join(self.tmp, "bad.txt")
        with open(bad, "w", encoding="utf-8") as f:
            f.write("no key here\n\nanother line\n")
        with self.assertRaises(vw_decrypt.DecryptError):
            vw_decrypt.read_key_file(bad)

    def test_extract_refuses_non_empty_output(self):
        out = os.path.join(self.tmp, "out")
        os.makedirs(out)
        with open(os.path.join(out, "existing.txt"), "w", encoding="utf-8") as f:
            f.write("keep")
        with self.assertRaises(vw_decrypt.DecryptError):
            vw_decrypt.extract_archive(os.path.join(self.tmp, "whatever.tar.gz"), out)
        self.assertTrue(os.path.isfile(os.path.join(out, "existing.txt")))

    def test_cli_info_reports_encrypted_format(self):
        # 只写 VWBK2 文件头，info 不接触密钥，也不需要完整密文
        p = os.path.join(self.tmp, "demo.tar.gz.enc")
        with open(p, "wb") as f:
            f.write(vw_decrypt.MAGIC2)
            hb = b'{"v":2,"kdf":"scrypt","cipher":"AES-256-GCM","chunk_size":1048576}'
            import struct
            f.write(struct.pack(">I", len(hb)))
            f.write(hb)
        self.assertEqual(vw_decrypt.main(["info", p]), 0)


if __name__ == "__main__":
    unittest.main()