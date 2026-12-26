"""备份加密层：配置凭据 enc:v2 加解密、备份文件 VWBK1/VWBK2 加解密、恢复密钥管理。"""
import base64
import hashlib
import json
import os
import secrets
import struct
import uuid
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from . import base
from .base import ( BACKUP_MAGIC, BACKUP_MAGIC_V2, BackupError, ENCRYPT_CHUNK, SECRET_FIELDS, _db, _iso, _now,
    init_store)


def _config_key_material():
    env_key = os.environ.get("BACKUP_CONFIG_KEY", "").strip()
    if env_key:
        return env_key
    try:
        with open(base.CONFIG_KEY_FILE, "r", encoding="utf-8") as f:
            val = f.read().strip()
            if val:
                return val
    except FileNotFoundError:
        pass
    directory = os.path.dirname(base.CONFIG_KEY_FILE) or "."
    os.makedirs(directory, exist_ok=True)
    val = secrets.token_urlsafe(48)
    try:
        fd = os.open(base.CONFIG_KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(val)
        return val
    except FileExistsError:
        with open(base.CONFIG_KEY_FILE, "r", encoding="utf-8") as f:
            return f.read().strip()


def _config_cipher_key():
    base = (b"vw-backup-config-v2|" + _config_key_material().encode("utf-8"))
    return hashlib.sha256(base).digest()


def _legacy_config_cipher_key():
    base = (os.environ.get("SECRET_KEY", "") + "|vw-backup-config-v1").encode()
    return hashlib.sha256(base).digest()


def _enc_secret(val):
    if not val:
        return ""
    nonce = os.urandom(12)
    ct = AESGCM(_config_cipher_key()).encrypt(nonce, str(val).encode(), None)
    return "enc:v2:" + base64.b64encode(nonce + ct).decode()


def _dec_secret(val):
    if not val:
        return ""
    s = str(val)
    if s.startswith("enc:v2:"):
        key, payload = _config_cipher_key(), s[7:]
    elif s.startswith("enc:v1:"):
        key, payload = _legacy_config_cipher_key(), s[7:]
    else:
        return s
    try:
        raw = base64.b64decode(payload)
        nonce, ct = raw[:12], raw[12:]
        return AESGCM(key).decrypt(nonce, ct, None).decode()
    except Exception:
        return ""


def migrate_destination_secrets():
    """把旧版由 SECRET_KEY 派生的 enc:v1 目标凭据迁移为新版 enc:v2 独立密钥加密。"""
    init_store()
    with _db() as c:
        rows = c.execute("SELECT * FROM destinations").fetchall()
    migrated = 0
    for row in rows:
        if "enc:v1:" not in (row["config_json"] or ""):
            continue
        cfg = _decode_config(row)
        new_json = _encode_config(row["type"], cfg)
        with _db() as c:
            c.execute("UPDATE destinations SET config_json=?, updated_at=? WHERE id=?",
                      (new_json, _iso(_now()), row["id"]))
        migrated += 1
    return migrated


def _decode_config(row):
    try:
        cfg = json.loads(row["config_json"] or "{}")
    except Exception:
        cfg = {}
    for sf in SECRET_FIELDS.get(row["type"], []):
        if cfg.get(sf):
            cfg[sf] = _dec_secret(cfg[sf])
        else:
            cfg[sf] = ""
    return cfg


def _encode_config(dtype, cfg):
    out = dict(cfg or {})
    for sf in SECRET_FIELDS.get(dtype, []):
        out[sf] = _enc_secret(out.get(sf, "")) if out.get(sf) else ""
    return json.dumps(out, ensure_ascii=False)


def _derive_key(passphrase, salt, n, r, p):
    return hashlib.scrypt(
        passphrase.encode("utf-8"), salt=salt, n=n, r=r, p=p,
        maxmem=256 * 1024 * 1024, dklen=32,
    )


def encrypt_backup_bytes(data, passphrase):
    salt = os.urandom(16)
    nonce = os.urandom(12)
    n, r, p = 16384, 8, 1
    key = _derive_key(passphrase, salt, n, r, p)
    header = {
        "v": 1, "kdf": "scrypt", "n": n, "r": r, "p": p,
        "salt": base64.b64encode(salt).decode(),
        "nonce": base64.b64encode(nonce).decode(),
        "cipher": "AES-256-GCM",
    }
    hb = json.dumps(header, separators=(",", ":"), sort_keys=True).encode()
    prefix = BACKUP_MAGIC + struct.pack(">I", len(hb)) + hb
    ct = AESGCM(key).encrypt(nonce, data, prefix)
    return prefix + ct


def decrypt_backup_bytes(blob, passphrase):
    if not blob.startswith(BACKUP_MAGIC):
        raise BackupError("不是有效的加密备份文件")
    try:
        hlen = struct.unpack(">I", blob[5:9])[0]
        header_end = 9 + hlen
        header = json.loads(blob[9:header_end].decode())
        salt = base64.b64decode(header["salt"])
        nonce = base64.b64decode(header["nonce"])
        n = int(header.get("n", 16384))
        r = int(header.get("r", 8))
        p = int(header.get("p", 1))
        key = _derive_key(passphrase, salt, n, r, p)
        return AESGCM(key).decrypt(nonce, blob[header_end:], blob[:header_end])
    except InvalidTag:
        raise BackupError("备份解密失败：恢复密钥/口令不正确，或文件已损坏")
    except BackupError:
        raise
    except Exception as e:
        raise BackupError(f"备份文件格式错误：{e}")


def _sha256_file(path, chunk_size=1024 * 1024):
    h = hashlib.sha256()
    size = 0
    with open(path, "rb") as f:
        while True:
            buf = f.read(chunk_size)
            if not buf:
                break
            size += len(buf)
            h.update(buf)
    return h.hexdigest(), size


def _file_head(path, n=16):
    try:
        with open(path, "rb") as f:
            return f.read(n)
    except OSError as e:
        raise BackupError(f"读取文件失败：{e}", 502)


def encrypt_backup_file(src_path, dst_path, passphrase):
    """VWBK2 流式加密：固定大小分块 AES-256-GCM，适合大体积 tar.gz（低内存占用）。"""
    salt = os.urandom(16)
    nonce_prefix = os.urandom(8)
    n, r, p = 16384, 8, 1
    key = _derive_key(passphrase, salt, n, r, p)
    header = {
        "v": 2, "kdf": "scrypt", "n": n, "r": r, "p": p,
        "salt": base64.b64encode(salt).decode(),
        "nonce_prefix": base64.b64encode(nonce_prefix).decode(),
        "chunk_size": ENCRYPT_CHUNK,
        "cipher": "AES-256-GCM",
    }
    hb = json.dumps(header, separators=(",", ":"), sort_keys=True).encode()
    prefix = BACKUP_MAGIC_V2 + struct.pack(">I", len(hb)) + hb
    aead = AESGCM(key)
    try:
        with open(src_path, "rb") as src, open(dst_path, "wb") as dst:
            dst.write(prefix)
            idx = 0
            while True:
                chunk = src.read(ENCRYPT_CHUNK)
                if not chunk and idx > 0:
                    break
                # 每个分块 nonce = 8 字节前缀 + 4 字节块序号；AAD 绑定文件头与块序号
                nonce = nonce_prefix + struct.pack(">I", idx)
                aad = prefix + struct.pack(">Q", idx)
                ct = aead.encrypt(nonce, chunk, aad)
                dst.write(struct.pack(">I", len(ct)))
                dst.write(ct)
                idx += 1
                if len(chunk) < ENCRYPT_CHUNK:
                    break
    except OSError as e:
        raise BackupError(f"加密写入失败：{e}", 502)


def decrypt_backup_file(src_path, dst_path, passphrase):
    """解密 VWBK1（兼容旧备份）或 VWBK2（流式）到目标文件。"""
    head = _file_head(src_path, 5)
    if head == BACKUP_MAGIC:
        with open(src_path, "rb") as f:
            blob = f.read()
        plain = decrypt_backup_bytes(blob, passphrase)
        with open(dst_path, "wb") as f:
            f.write(plain)
        return
    if head != BACKUP_MAGIC_V2:
        raise BackupError("不是有效的加密备份文件")
    tmp_path = dst_path + ".tmp-" + uuid.uuid4().hex[:8]
    try:
        with open(src_path, "rb") as src:
            magic = src.read(5)
            if magic != BACKUP_MAGIC_V2:
                raise BackupError("不是有效的加密备份文件")
            hlen_raw = src.read(4)
            if len(hlen_raw) != 4:
                raise BackupError("加密备份文件头不完整")
            hlen = struct.unpack(">I", hlen_raw)[0]
            if hlen <= 0 or hlen > 65536:
                raise BackupError("加密备份文件头长度异常")
            hb = src.read(hlen)
            if len(hb) != hlen:
                raise BackupError("加密备份文件头不完整")
            header = json.loads(hb.decode())
            salt = base64.b64decode(header["salt"])
            nonce_prefix = base64.b64decode(header["nonce_prefix"])
            chunk_size = int(header.get("chunk_size", ENCRYPT_CHUNK))
            if chunk_size < 1 or chunk_size > 16 * 1024 * 1024:
                raise BackupError("加密备份分块大小异常")
            prefix = BACKUP_MAGIC_V2 + hlen_raw + hb
            n = int(header.get("n", 16384))
            r = int(header.get("r", 8))
            p = int(header.get("p", 1))
            key = _derive_key(passphrase, salt, n, r, p)
            aead = AESGCM(key)
            records = 0
            with open(tmp_path, "wb") as dst:
                while True:
                    sz_raw = src.read(4)
                    if not sz_raw:
                        break
                    if len(sz_raw) != 4:
                        raise BackupError("加密备份分块头不完整")
                    sz = struct.unpack(">I", sz_raw)[0]
                    if sz < 16 or sz > chunk_size + 16:
                        raise BackupError("加密备份分块长度异常")
                    ct = src.read(sz)
                    if len(ct) != sz:
                        raise BackupError("加密备份文件被截断")
                    nonce = nonce_prefix + struct.pack(">I", records)
                    aad = prefix + struct.pack(">Q", records)
                    try:
                        chunk = aead.decrypt(nonce, ct, aad)
                    except InvalidTag:
                        raise BackupError("备份解密失败：恢复密钥/口令不正确，或文件已损坏")
                    dst.write(chunk)
                    records += 1
            if records == 0:
                raise BackupError("加密备份文件不完整")
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, dst_path)
        tmp_path = None
    except BackupError:
        raise
    except Exception as e:
        raise BackupError(f"备份文件格式错误：{e}")
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def get_backup_key():
    try:
        with open(base.KEY_FILE, "r", encoding="utf-8") as f:
            v = f.read().strip()
            return v or None
    except FileNotFoundError:
        return None


def set_backup_key(passphrase):
    passphrase = (passphrase or "").strip()
    if len(passphrase) < 8:
        raise BackupError("恢复密钥/口令至少需要 8 个字符")
    os.makedirs(os.path.dirname(base.KEY_FILE) or ".", exist_ok=True)
    tmp = base.KEY_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(passphrase)
    os.chmod(tmp, 0o600)
    os.replace(tmp, base.KEY_FILE)
    os.chmod(base.KEY_FILE, 0o600)
    return passphrase


def generate_backup_key():
    return set_backup_key(secrets.token_urlsafe(32))
