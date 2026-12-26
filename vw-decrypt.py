#!/usr/bin/env python3
"""独立解密/解包 Vaultwarden 备份（不依赖管理后台）。

支持 VWBK1（旧单块）与 VWBK2（AES-256-GCM 流式分块）加密备份，
以及明文 .sqlite3 / .tar.gz 完整备份。仅依赖 Python 3 与 cryptography。

示例：
  vw-decrypt decrypt backup.tar.gz.enc -o backup.tar.gz --key-file vw-backup-recovery-key.txt
  vw-decrypt extract backup.tar.gz.enc -o ./restored-data --key-file vw-backup-recovery-key.txt
  vw-decrypt info backup.tar.gz.enc
"""
import argparse
import base64
import getpass
import hashlib
import json
import os
import shutil
import sqlite3
import struct
import sys
import tarfile
import tempfile
from urllib.parse import quote

try:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
except ImportError:
    print("缺少依赖 cryptography：请先执行 pip install cryptography，或使用网关镜像运行本脚本。", file=sys.stderr)
    sys.exit(2)

MAGIC1 = b"VWBK1"
MAGIC2 = b"VWBK2"
MAX_HEADER = 65536
MAX_MEMBERS = 200000
MAX_UNCOMPRESSED = 1024 * 1024 * 1024 * 1024


class DecryptError(Exception):
    pass


def derive_key(passphrase, salt, n, r, p):
    try:
        return hashlib.scrypt(
            passphrase.encode("utf-8"), salt=salt, n=n, r=r, p=p,
            maxmem=256 * 1024 * 1024, dklen=32,
        )
    except ValueError as e:
        raise DecryptError(f"scrypt 参数无效：{e}")


def _read_header(f, magic):
    hlen_raw = f.read(4)
    if len(hlen_raw) != 4:
        raise DecryptError("加密备份文件头不完整")
    hlen = struct.unpack(">I", hlen_raw)[0]
    if hlen <= 0 or hlen > MAX_HEADER:
        raise DecryptError("加密备份文件头长度异常")
    hb = f.read(hlen)
    if len(hb) != hlen:
        raise DecryptError("加密备份文件头不完整")
    try:
        header = json.loads(hb.decode("utf-8"))
    except Exception as e:
        raise DecryptError(f"加密备份文件头格式错误：{e}")
    if not isinstance(header, dict):
        raise DecryptError("加密备份文件头格式错误")
    return header, magic + hlen_raw + hb


def decrypt_v1(src_path, dst_path, passphrase):
    with open(src_path, "rb") as f:
        blob = f.read()
    if not blob.startswith(MAGIC1):
        raise DecryptError("不是有效的加密备份文件")
    if len(blob) < 9:
        raise DecryptError("加密备份文件头不完整")
    hlen = struct.unpack(">I", blob[5:9])[0]
    if hlen <= 0 or hlen > MAX_HEADER or 9 + hlen > len(blob):
        raise DecryptError("加密备份文件头长度异常")
    prefix = blob[:9 + hlen]
    try:
        header = json.loads(blob[9:9 + hlen].decode("utf-8"))
        salt = base64.b64decode(header["salt"])
        nonce = base64.b64decode(header["nonce"])
        n = int(header.get("n", 16384))
        r = int(header.get("r", 8))
        p = int(header.get("p", 1))
        key = derive_key(passphrase, salt, n, r, p)
        plain = AESGCM(key).decrypt(nonce, blob[9 + hlen:], prefix)
    except InvalidTag:
        raise DecryptError("备份解密失败：恢复密钥/口令不正确，或文件已损坏")
    except DecryptError:
        raise
    except Exception as e:
        raise DecryptError(f"加密备份文件格式错误：{e}")
    _write_file(dst_path, plain)


def decrypt_v2(src_path, dst_path, passphrase):
    tmp_path = None
    try:
        with open(src_path, "rb") as src:
            magic = src.read(5)
            if magic != MAGIC2:
                raise DecryptError("不是有效的加密备份文件")
            header, prefix = _read_header(src, magic)
            if header.get("cipher") != "AES-256-GCM":
                raise DecryptError("不支持的加密算法")
            salt = base64.b64decode(header["salt"])
            nonce_prefix = base64.b64decode(header["nonce_prefix"])
            if len(nonce_prefix) != 8:
                raise DecryptError("加密备份 nonce 前缀长度异常")
            chunk_size = int(header.get("chunk_size", 1024 * 1024))
            if chunk_size < 1 or chunk_size > 16 * 1024 * 1024:
                raise DecryptError("加密备份分块大小异常")
            key = derive_key(passphrase, salt, int(header.get("n", 16384)),
                             int(header.get("r", 8)), int(header.get("p", 1)))
            aead = AESGCM(key)
            fd, tmp_path = tempfile.mkstemp(prefix="vw-decrypt-", suffix=".part", dir=os.path.dirname(os.path.abspath(dst_path)) or ".")
            os.close(fd)
            records = 0
            with open(tmp_path, "wb") as dst:
                while True:
                    sz_raw = src.read(4)
                    if not sz_raw:
                        break
                    if len(sz_raw) != 4:
                        raise DecryptError("加密备份分块头不完整")
                    sz = struct.unpack(">I", sz_raw)[0]
                    if sz < 16 or sz > chunk_size + 16:
                        raise DecryptError("加密备份分块长度异常")
                    ct = src.read(sz)
                    if len(ct) != sz:
                        raise DecryptError("加密备份文件被截断")
                    nonce = nonce_prefix + struct.pack(">I", records)
                    aad = prefix + struct.pack(">Q", records)
                    try:
                        chunk = aead.decrypt(nonce, ct, aad)
                    except InvalidTag:
                        raise DecryptError("备份解密失败：恢复密钥/口令不正确，或文件已损坏")
                    dst.write(chunk)
                    records += 1
            if records == 0:
                raise DecryptError("加密备份文件不完整")
        replace_file(tmp_path, dst_path)
        tmp_path = None
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def is_encrypted(path):
    with open(path, "rb") as f:
        head = f.read(5)
    return head in (MAGIC1, MAGIC2)


def decrypt_file(src_path, dst_path, passphrase):
    with open(src_path, "rb") as f:
        magic = f.read(5)
    if magic == MAGIC1:
        decrypt_v1(src_path, dst_path, passphrase)
    elif magic == MAGIC2:
        decrypt_v2(src_path, dst_path, passphrase)
    else:
        raise DecryptError("不是 VWBK1 / VWBK2 加密备份文件")


def _write_file(path, data):
    directory = os.path.dirname(os.path.abspath(path))
    if directory:
        os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="vw-decrypt-", suffix=".part", dir=directory)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        replace_file(tmp, path)
        tmp = None
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def replace_file(src, dst):
    if os.path.exists(dst):
        os.chmod(dst, 0o600)
    os.replace(src, dst)
    try:
        os.chmod(dst, 0o600)
    except OSError:
        pass


def read_key_file(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read(1024 * 1024)
    except OSError as e:
        raise DecryptError(f"读取密钥文件失败：{e}")
    lines = [x.strip() for x in text.splitlines()]
    for i, line in enumerate(lines):
        low = line.lower()
        if low.startswith("recovery key") and low.endswith(":"):
            for nxt in lines[i + 1:]:
                if nxt:
                    return nxt
        if low.startswith("key:"):
            val = line.split(":", 1)[1].strip()
            if val:
                return val
    values = [x for x in lines if x and not set(x) <= set("=- ")]
    if len(values) == 1:
        return values[0]
    raise DecryptError("密钥文件中找不到恢复密钥")


def resolve_key(args):
    if getattr(args, "key", None):
        key = args.key.strip()
    elif getattr(args, "key_file", None):
        key = read_key_file(args.key_file)
    elif os.environ.get("VW_BACKUP_KEY", "").strip():
        key = os.environ["VW_BACKUP_KEY"].strip()
    elif sys.stdin.isatty():
        key = getpass.getpass("恢复密钥 / 口令：").strip()
    else:
        raise DecryptError("缺少恢复密钥：请使用 --key、--key-file、环境变量 VW_BACKUP_KEY 或交互输入")
    if not key:
        raise DecryptError("恢复密钥不能为空")
    return key


def _safe_tar_name(name):
    if not name or name.startswith("/") or "\\" in name:
        raise DecryptError("压缩包包含非法路径")
    parts = [p for p in name.split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        raise DecryptError("压缩包包含非法路径")
    norm = "/".join(parts)
    if norm != "manifest.json" and not norm.startswith("data/"):
        raise DecryptError(f"压缩包包含未知路径：{norm}")
    return norm


def _validate_extracted_db(path):
    with open(path, "rb") as f:
        if f.read(16) != b"SQLite format 3\x00":
            raise DecryptError("备份数据库格式错误")
    con = None
    try:
        con = sqlite3.connect("file:" + quote(os.path.abspath(path)) + "?mode=ro", uri=True)
        chk = con.execute("PRAGMA integrity_check").fetchone()
        if not chk or str(chk[0]).lower() != "ok":
            raise DecryptError(f"SQLite 完整性检查失败：{chk[0] if chk else 'unknown'}")
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        missing = [x for x in ("users", "ciphers") if x not in tables]
        if missing:
            raise DecryptError("备份数据库缺少关键表：" + ", ".join(missing))
    except sqlite3.Error as e:
        raise DecryptError(f"读取 SQLite 数据库失败：{e}")
    finally:
        if con is not None:
            con.close()


def extract_archive(tar_path, out_dir):
    out_dir = os.path.abspath(out_dir)
    if os.path.exists(out_dir) and os.listdir(out_dir):
        raise DecryptError(f"输出目录非空：{out_dir}（请换一个空目录）")
    parent = os.path.dirname(out_dir) or "."
    os.makedirs(parent, exist_ok=True)
    stage = tempfile.mkdtemp(prefix=".vw-extract-", dir=parent)
    manifest = None
    manifest_seen = 0
    db_seen = 0
    members = 0
    total = 0
    attachments = 0
    sends = 0
    db_hash = hashlib.sha256()
    try:
        with tarfile.open(tar_path, "r:gz") as tf:
            for m in tf:
                members += 1
                if members > MAX_MEMBERS:
                    raise DecryptError("压缩包文件数量过多")
                name = _safe_tar_name(m.name)
                target = os.path.join(stage, *name.split("/"))
                base = os.path.abspath(stage)
                if os.path.commonpath([base, os.path.abspath(target)]) != base:
                    raise DecryptError("压缩包路径越界")
                if m.isdir():
                    os.makedirs(target, exist_ok=True)
                    continue
                if not m.isfile():
                    raise DecryptError("压缩包包含不支持的文件类型（链接/设备等）")
                total += max(0, int(m.size))
                if total > MAX_UNCOMPRESSED:
                    raise DecryptError("压缩包解压体积超过安全上限")
                os.makedirs(os.path.dirname(target), exist_ok=True)
                src = tf.extractfile(m)
                if src is None:
                    raise DecryptError("无法读取压缩包内容")
                with open(target, "wb") as dst:
                    while True:
                        buf = src.read(1024 * 1024)
                        if not buf:
                            break
                        dst.write(buf)
                        if name == "data/db.sqlite3":
                            db_hash.update(buf)
                try:
                    os.chmod(target, m.mode & 0o777)
                except OSError:
                    pass
                if name == "manifest.json":
                    manifest_seen += 1
                    if manifest_seen > 1:
                        raise DecryptError("压缩包包含重复的 manifest.json")
                    if os.path.getsize(target) > 2 * 1024 * 1024:
                        raise DecryptError("manifest.json 过大")
                    try:
                        with open(target, "r", encoding="utf-8") as mf:
                            manifest = json.load(mf)
                    except Exception as e:
                        raise DecryptError(f"manifest.json 格式错误：{e}")
                elif name == "data/db.sqlite3":
                    db_seen += 1
                    if db_seen > 1:
                        raise DecryptError("压缩包包含重复的 data/db.sqlite3")
                elif name.startswith("data/attachments/"):
                    attachments += 1
                elif name.startswith("data/sends/"):
                    sends += 1
        if not isinstance(manifest, dict) or manifest.get("format") != "vaultwarden-full-backup" or int(manifest.get("version") or 0) != 1:
            raise DecryptError("完整备份 manifest 缺失或格式错误")
        if db_seen != 1:
            raise DecryptError("完整备份缺少 data/db.sqlite3")
        db_sha = db_hash.hexdigest()
        if str(manifest.get("db_sha256") or "") != db_sha:
            raise DecryptError("完整备份数据库校验不一致")
        _validate_extracted_db(os.path.join(stage, "data", "db.sqlite3"))

        data_stage = os.path.join(stage, "data")
        if not os.path.isdir(data_stage):
            raise DecryptError("完整备份缺少 data 目录")
        os.makedirs(out_dir, exist_ok=True)
        for entry in os.listdir(data_stage):
            shutil.move(os.path.join(data_stage, entry), os.path.join(out_dir, entry))
        return {
            "output": out_dir,
            "db_sha256": db_sha,
            "attachments_files": attachments,
            "sends_files": sends,
            "created_at": manifest.get("created_at") or "",
        }
    except (tarfile.TarError, OSError, EOFError) as e:
        raise DecryptError(f"完整备份处理失败：{e}")
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def cmd_decrypt(args):
    if not os.path.isfile(args.input):
        raise DecryptError(f"找不到输入文件：{args.input}")
    output = args.output
    if not output:
        output = args.input[:-4] if args.input.endswith(".enc") else args.input + ".decrypted"
    if os.path.exists(output) and not args.force:
        raise DecryptError(f"输出文件已存在：{output}（使用 --force 覆盖）")
    parent = os.path.dirname(os.path.abspath(output))
    if parent:
        os.makedirs(parent, exist_ok=True)
    decrypt_file(args.input, output, resolve_key(args))
    print(f"解密完成：{output}")


def cmd_extract(args):
    if not os.path.isfile(args.input):
        raise DecryptError(f"找不到输入文件：{args.input}")
    tmp_dir = None
    archive = args.input
    try:
        if is_encrypted(args.input):
            tmp_dir = tempfile.mkdtemp(prefix="vw-extract-src-")
            archive = os.path.join(tmp_dir, "backup.tar.gz")
            decrypt_file(args.input, archive, resolve_key(args))
        info = extract_archive(archive, args.output)
        print(f"校验并解包完成：{info['output']}")
        print(f"数据库 SHA-256：{info['db_sha256']}")
        print(f"附件 {info['attachments_files']} 个 / Send {info['sends_files']} 个")
        print("这是 Vaultwarden 数据目录副本；恢复前请先停止 Vaultwarden，并自行保留当前数据备份。")
    finally:
        if tmp_dir:
            shutil.rmtree(tmp_dir, ignore_errors=True)


def cmd_info(args):
    if not os.path.isfile(args.input):
        raise DecryptError(f"找不到输入文件：{args.input}")
    with open(args.input, "rb") as f:
        magic = f.read(5)
    if magic in (MAGIC1, MAGIC2):
        with open(args.input, "rb") as f:
            magic = f.read(5)
            header, _prefix = _read_header(f, magic)
        kind = "VWBK1 (legacy single-chunk)" if magic == MAGIC1 else "VWBK2 (streaming chunked)"
        print(f"格式：{kind}")
        print(f"加密：{header.get('cipher', '?')} / KDF：{header.get('kdf', '?')}")
        if magic == MAGIC2:
            print(f"分块大小：{header.get('chunk_size', '?')} 字节")
    elif magic.startswith(b"\x1f\x8b"):
        print("格式：明文 tar.gz 完整备份")
    else:
        print("格式：未知或明文数据库文件（需用 sqlite3 查看）")


def build_parser():
    p = argparse.ArgumentParser(prog="vw-decrypt", description="独立解密/解包 Vaultwarden 备份（VWBK1/VWBK2）")
    sub = p.add_subparsers(dest="cmd", required=True)

    def key_args(sp):
        g = sp.add_mutually_exclusive_group()
        g.add_argument("--key", help="恢复密钥/口令（不推荐写在命令历史中）")
        g.add_argument("--key-file", help="包含恢复密钥的文件（支持后台导出的 vw-backup-recovery-key.txt）")

    d = sub.add_parser("decrypt", help="解密 .enc 为 .sqlite3 或 .tar.gz")
    d.add_argument("input")
    d.add_argument("-o", "--output")
    d.add_argument("-f", "--force", action="store_true", help="覆盖已存在的输出文件")
    key_args(d)
    d.set_defaults(func=cmd_decrypt)

    e = sub.add_parser("extract", help="校验并解包完整备份（可自动解密）到空目录")
    e.add_argument("input")
    e.add_argument("-o", "--output", required=True, help="输出数据目录，必须不存在或为空")
    key_args(e)
    e.set_defaults(func=cmd_extract)

    i = sub.add_parser("info", help="查看备份格式信息（不需要密钥）")
    i.add_argument("input")
    i.set_defaults(func=cmd_info)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
    except DecryptError as e:
        print(f"错误：{e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())