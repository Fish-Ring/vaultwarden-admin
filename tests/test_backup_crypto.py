import hashlib
import io
import os
import shutil
import sqlite3
import tarfile
import tempfile
import unittest

from tests import testutil  # noqa: F401  必须先于 backup 导入
import backup

vw_decrypt = testutil.load_vw_decrypt()


def _make_mini_vault(data_dir):
    os.makedirs(os.path.join(data_dir, "attachments", "cipher-1"), exist_ok=True)
    os.makedirs(os.path.join(data_dir, "sends"), exist_ok=True)
    with open(os.path.join(data_dir, "attachments", "cipher-1", "att-1"), "wb") as f:
        f.write(b"attachment-sentinel")
    with open(os.path.join(data_dir, "sends", "send-1"), "wb") as f:
        f.write(b"send-sentinel")
    with open(os.path.join(data_dir, "config.json"), "w", encoding="utf-8") as f:
        f.write('{"domain":"https://example.test"}')
    with open(os.path.join(data_dir, "rsa_key.pem"), "w", encoding="utf-8") as f:
        f.write("dummy-key")
    db_path = os.path.join(data_dir, "db.sqlite3")
    con = sqlite3.connect(db_path)
    try:
        con.executescript(
            """
            CREATE TABLE users (uuid TEXT PRIMARY KEY, email TEXT);
            CREATE TABLE ciphers (uuid TEXT PRIMARY KEY, user_uuid TEXT);
            CREATE TABLE attachments (id TEXT, cipher_uuid TEXT);
            INSERT INTO users VALUES ('u-1', 'admin@example.test');
            INSERT INTO ciphers VALUES ('cipher-1', 'u-1');
            INSERT INTO attachments VALUES ('att-1', 'cipher-1');
            """
        )
        con.commit()
    finally:
        con.close()


class BackupCryptoTest(unittest.TestCase):
    def setUp(self):
        for name in os.listdir(testutil.VW_DATA_DIR):
            p = os.path.join(testutil.VW_DATA_DIR, name)
            shutil.rmtree(p, ignore_errors=True) if os.path.isdir(p) else os.unlink(p)
        self.tmp = tempfile.mkdtemp(prefix="vw-backup-test-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_vwbk2_roundtrip_multichunk_and_wrong_key(self):
        plain = os.urandom(backup.ENCRYPT_CHUNK * 2 + 12345)
        src = os.path.join(self.tmp, "plain.tar.gz")
        enc = os.path.join(self.tmp, "plain.tar.gz.enc")
        out = os.path.join(self.tmp, "out.tar.gz")
        with open(src, "wb") as f:
            f.write(plain)
        backup.encrypt_backup_file(src, enc, "correct-horse-123")
        with open(enc, "rb") as f:
            self.assertEqual(f.read(5), backup.BACKUP_MAGIC_V2)
        backup.decrypt_backup_file(enc, out, "correct-horse-123")
        with open(out, "rb") as f:
            self.assertEqual(f.read(), plain)

        wrong = os.path.join(self.tmp, "wrong.out")
        with self.assertRaises(backup.BackupError):
            backup.decrypt_backup_file(enc, wrong, "wrong-key-123")
        self.assertFalse(os.path.exists(wrong))

        truncated = os.path.join(self.tmp, "truncated.tar.gz.enc")
        with open(enc, "rb") as f:
            blob = f.read()
        with open(truncated, "wb") as f:
            f.write(blob[:-100])
        with self.assertRaises(backup.BackupError):
            backup.decrypt_backup_file(truncated, wrong, "correct-horse-123")

    def test_vwbk1_compat_and_standalone_decrypt(self):
        blob = backup.encrypt_backup_bytes(b"legacy-payload", "legacy-pass-123")
        src = os.path.join(self.tmp, "legacy.enc")
        with open(src, "wb") as f:
            f.write(blob)
        out1 = os.path.join(self.tmp, "out1.bin")
        out2 = os.path.join(self.tmp, "out2.bin")
        backup.decrypt_backup_file(src, out1, "legacy-pass-123")
        vw_decrypt.decrypt_file(src, out2, "legacy-pass-123")
        for p in (out1, out2):
            with open(p, "rb") as f:
                self.assertEqual(f.read(), b"legacy-payload")

    def test_full_archive_create_validate_and_extract(self):
        _make_mini_vault(testutil.VW_DATA_DIR)
        tar_path = os.path.join(self.tmp, "full.tar.gz")
        backup.create_full_backup_tar(tar_path)
        info = backup.validate_full_archive(tar_path)
        self.assertEqual(info["format"], "full")
        self.assertEqual(info["attachments_files"], 1)
        self.assertEqual(info["sends_files"], 1)

        out_dir = os.path.join(self.tmp, "restored")
        extracted = vw_decrypt.extract_archive(tar_path, out_dir)
        self.assertEqual(extracted["attachments_files"], 1)
        self.assertTrue(os.path.isfile(os.path.join(out_dir, "db.sqlite3")))
        with open(os.path.join(out_dir, "attachments", "cipher-1", "att-1"), "rb") as f:
            self.assertEqual(f.read(), b"attachment-sentinel")
        with open(os.path.join(out_dir, "db.sqlite3"), "rb") as f:
            self.assertEqual(hashlib.sha256(f.read()).hexdigest(), extracted["db_sha256"])

    def test_archive_rejects_path_traversal_and_symlinks(self):
        bad_tar = os.path.join(self.tmp, "bad.tar.gz")
        with tarfile.open(bad_tar, "w:gz") as tf:
            info = tarfile.TarInfo("../evil.txt")
            info.size = 3
            tf.addfile(info, io.BytesIO(b"bad"))
        with self.assertRaises(backup.BackupError):
            backup.validate_full_archive(bad_tar)
        with self.assertRaises(vw_decrypt.DecryptError):
            vw_decrypt.extract_archive(bad_tar, os.path.join(self.tmp, "bad-out"))

        link_tar = os.path.join(self.tmp, "link.tar.gz")
        with tarfile.open(link_tar, "w:gz") as tf:
            info = tarfile.TarInfo("data/link")
            info.type = tarfile.SYMTYPE
            info.linkname = "/etc/passwd"
            tf.addfile(info)
        with self.assertRaises(backup.BackupError):
            backup.validate_full_archive(link_tar)
        with self.assertRaises(vw_decrypt.DecryptError):
            vw_decrypt.extract_archive(link_tar, os.path.join(self.tmp, "link-out"))

    def test_encrypted_full_archive_extract_via_standalone(self):
        _make_mini_vault(testutil.VW_DATA_DIR)
        tar_path = os.path.join(self.tmp, "full.tar.gz")
        enc_path = os.path.join(self.tmp, "full.tar.gz.enc")
        backup.create_full_backup_tar(tar_path)
        backup.encrypt_backup_file(tar_path, enc_path, "full-backup-pass")
        out_dir = os.path.join(self.tmp, "restored-enc")
        decrypted = os.path.join(self.tmp, "full.dec.tar.gz")
        vw_decrypt.decrypt_file(enc_path, decrypted, "full-backup-pass")
        info = vw_decrypt.extract_archive(decrypted, out_dir)
        self.assertEqual(info["attachments_files"], 1)


if __name__ == "__main__":
    unittest.main()