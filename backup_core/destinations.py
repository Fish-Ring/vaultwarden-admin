"""存储目标层：本地 / WebDAV / S3 目标配置、上传校验重试、下载与删除。"""
import json
import os
import shutil
import time
import uuid
import xml.etree.ElementTree as ET
from urllib.parse import quote, urlparse
import requests
from . import base
from .base import BackupError, DEST_TYPES, SECRET_FIELDS, _db, _iso, _now, init_store
from .crypto import _decode_config, _encode_config


def _clean_rel_dir(s):
    s = (s or "").strip().strip("/")
    if not s:
        return ""
    parts = []
    for p in s.split("/"):
        p = p.strip()
        if not p or p in (".", ".."):
            continue
        parts.append(p)
    return "/".join(parts)


def _normalize_destination_config(dtype, cfg, existing=None):
    cfg = cfg or {}
    existing = existing or {}
    if dtype == "local":
        directory = (cfg.get("directory") or "/backups").strip()
        if not directory:
            directory = "/backups"
        directory = os.path.normpath(directory)
        if not (directory == base.LOCAL_ROOT or directory.startswith(base.LOCAL_ROOT.rstrip("/") + "/")):
            raise BackupError(f"本地目录必须位于 {base.LOCAL_ROOT} 下")
        return {"directory": directory}
    if dtype == "webdav":
        url = str(cfg.get("url") or existing.get("url") or "").strip().rstrip("/")
        if not url.startswith(("http://", "https://")):
            raise BackupError("WebDAV 地址需要以 http:// 或 https:// 开头")
        username = str(cfg.get("username") if cfg.get("username") is not None else existing.get("username", "")).strip()
        password = str(cfg.get("password") or "")
        if not password:
            password = existing.get("password", "")
        directory = _clean_rel_dir(cfg.get("directory") if cfg.get("directory") is not None else existing.get("directory", "vaultwarden"))
        if cfg.get("verify_tls") is None:
            verify_tls = existing.get("verify_tls", True)
        else:
            verify_tls = bool(cfg.get("verify_tls"))
        return {
            "url": url, "username": username, "password": password,
            "directory": directory, "verify_tls": verify_tls,
        }
    if dtype == "s3":
        bucket = str(cfg.get("bucket") or existing.get("bucket") or "").strip()
        if not bucket:
            raise BackupError("S3 需要填写 Bucket")
        endpoint_url = str(cfg.get("endpoint_url") if cfg.get("endpoint_url") is not None else existing.get("endpoint_url", "")).strip().rstrip("/")
        if endpoint_url and not endpoint_url.startswith(("http://", "https://")):
            raise BackupError("S3 Endpoint 需要以 http:// 或 https:// 开头（AWS 官方可留空）")
        region = str(cfg.get("region") if cfg.get("region") is not None else existing.get("region", "us-east-1")).strip() or "us-east-1"
        prefix = _clean_rel_dir(cfg.get("prefix") if cfg.get("prefix") is not None else existing.get("prefix", "vaultwarden"))
        access_key = str(cfg.get("access_key") if cfg.get("access_key") is not None else existing.get("access_key", "")).strip()
        secret_key = str(cfg.get("secret_key") or "")
        if not secret_key:
            secret_key = existing.get("secret_key", "")
        if not access_key or not secret_key:
            raise BackupError("S3 需要填写 Access Key 和 Secret Key")
        if cfg.get("path_style") is None:
            path_style = existing.get("path_style", False)
        else:
            path_style = bool(cfg.get("path_style"))
        return {
            "endpoint_url": endpoint_url, "region": region, "bucket": bucket,
            "prefix": prefix, "access_key": access_key, "secret_key": secret_key,
            "path_style": path_style,
        }
    raise BackupError("不支持的存储类型")


def _public_destination(row):
    cfg = _decode_config(row)
    out = dict(cfg)
    for sf in SECRET_FIELDS.get(row["type"], []):
        out["has_" + sf] = bool(out.get(sf))
        out[sf] = ""
    return {
        "id": row["id"],
        "name": row["name"],
        "type": row["type"],
        "enabled": bool(row["enabled"]),
        "config": out,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def list_destinations():
    init_store()
    with _db() as c:
        rows = c.execute("SELECT * FROM destinations ORDER BY id ASC").fetchall()
    return [_public_destination(r) for r in rows]


def get_destination_row(dest_id):
    with _db() as c:
        r = c.execute("SELECT * FROM destinations WHERE id=?", (int(dest_id),)).fetchone()
    return r


def save_destination(payload):
    init_store()
    did = payload.get("id")
    name = str(payload.get("name") or "").strip()
    dtype = str(payload.get("type") or "").strip()
    if not name:
        raise BackupError("请填写目标名称")
    if dtype not in DEST_TYPES:
        raise BackupError("不支持的存储类型")
    enabled = 1 if payload.get("enabled", True) else 0
    existing_row = None
    existing_cfg = {}
    if did:
        existing_row = get_destination_row(did)
        if not existing_row:
            raise BackupError("存储目标不存在", 404)
        existing_cfg = _decode_config(existing_row) if existing_row["type"] == dtype else {}
        if existing_row["type"] != dtype:
            existing_cfg = {}
    cfg = _normalize_destination_config(dtype, payload.get("config"), existing_cfg)
    stored = _encode_config(dtype, cfg)
    now = _iso(_now())
    if did:
        with _db() as c:
            c.execute(
                "UPDATE destinations SET name=?, type=?, config_json=?, enabled=?, updated_at=? WHERE id=?",
                (name, dtype, stored, enabled, now, int(did)),
            )
        return _public_destination(get_destination_row(did))
    with _db() as c:
        cur = c.execute(
            "INSERT INTO destinations (name,type,config_json,enabled,created_at,updated_at) VALUES (?,?,?,?,?,?)",
            (name, dtype, stored, enabled, now, now),
        )
        new_id = cur.lastrowid
    return _public_destination(get_destination_row(new_id))


def delete_destination(dest_id):
    init_store()
    row = get_destination_row(dest_id)
    if not row:
        raise BackupError("存储目标不存在", 404)
    with _db() as c:
        plans = c.execute("SELECT id,name,targets_json FROM plans").fetchall()
        for p in plans:
            try:
                targets = json.loads(p["targets_json"] or "[]")
            except Exception:
                targets = []
            if int(dest_id) in [int(x) for x in targets if str(x).isdigit()]:
                raise BackupError(f"目标正在被备份计划「{p['name']}」使用，请先修改或删除该计划")
        runs = c.execute("SELECT id,destinations_json FROM runs WHERE pruned=0").fetchall()
        for r in runs:
            try:
                res = json.loads(r["destinations_json"] or "[]")
            except Exception:
                res = []
            for x in res:
                if str(x.get("destination_id")) == str(dest_id) and x.get("status") == "success":
                    raise BackupError("存在引用该目标的历史备份，请先删除相关备份记录")
        c.execute("DELETE FROM destinations WHERE id=?", (int(dest_id),))
    return {"ok": True}


def _test_destination_config(dtype, cfg):
    if dtype == "local":
        directory = cfg["directory"]
        os.makedirs(directory, exist_ok=True)
        probe = os.path.join(directory, ".vw-write-test-" + uuid.uuid4().hex[:8])
        try:
            with open(probe, "w", encoding="utf-8") as f:
                f.write("ok")
            os.unlink(probe)
        except OSError as e:
            raise BackupError(f"本地目录不可写：{e}")
        return f"本地目录可写：{directory}"
    if dtype == "webdav":
        if cfg.get("directory"):
            _webdav_ensure_dir(cfg)
        else:
            try:
                r = requests.request(
                    "PROPFIND", cfg["url"].rstrip("/"), headers={"Depth": "0"},
                    auth=_webdav_auth(cfg), verify=bool(cfg.get("verify_tls", True)), timeout=30,
                )
            except requests.RequestException as e:
                raise BackupError(f"WebDAV 连接失败：{e}")
            if r.status_code in (401, 403):
                raise BackupError(f"WebDAV 认证失败或无权限（HTTP {r.status_code}）")
            if r.status_code not in (200, 207, 301, 302, 405):
                raise BackupError(f"WebDAV 连接失败（HTTP {r.status_code}）")
        return f"WebDAV 连接成功：{cfg['url']}"
    if dtype == "s3":
        client = _s3_client(cfg)
        from botocore.exceptions import BotoCoreError, ClientError
        try:
            client.head_bucket(Bucket=cfg["bucket"])
        except ClientError as e:
            code = str(e.response.get("Error", {}).get("Code", ""))
            if code in ("403", "AccessDenied", "Forbidden"):
                # 有些 S3 兼容服务不允许 HeadBucket，改试 ListObjects 只取 1 条
                try:
                    client.list_objects_v2(Bucket=cfg["bucket"], MaxKeys=1)
                except Exception as e2:
                    raise BackupError(f"S3 连接失败：{e2}")
            elif code in ("404", "NoSuchBucket"):
                raise BackupError("S3 Bucket 不存在")
            else:
                raise BackupError(f"S3 连接失败：{e}")
        except BotoCoreError as e:
            raise BackupError(f"S3 连接失败：{e}")
        return f"S3 连接成功：{cfg['bucket']}"
    raise BackupError("不支持的存储类型")


def test_destination(payload):
    init_store()
    did = payload.get("id")
    dtype = str(payload.get("type") or "").strip()
    if dtype not in DEST_TYPES:
        raise BackupError("不支持的存储类型")
    existing_cfg = {}
    if did:
        row = get_destination_row(did)
        if row and row["type"] == dtype:
            existing_cfg = _decode_config(row)
    cfg = _normalize_destination_config(dtype, payload.get("config"), existing_cfg)
    msg = _test_destination_config(dtype, cfg)
    return {"ok": True, "message": msg}


def _webdav_auth(cfg):
    if cfg.get("username"):
        return (cfg["username"], cfg.get("password") or "")
    return None


def _webdav_url(cfg, filename=None):
    url = cfg["url"].rstrip("/")
    dirs = [p for p in (cfg.get("directory") or "").split("/") if p]
    if dirs:
        url += "/" + "/".join(quote(p, safe="") for p in dirs)
    if filename:
        url += "/" + quote(filename, safe="")
    return url


def _webdav_ensure_dir(cfg):
    base = cfg["url"].rstrip("/")
    cur = base
    for p in [x for x in (cfg.get("directory") or "").split("/") if x]:
        cur += "/" + quote(p, safe="")
        try:
            r = requests.request(
                "MKCOL", cur, auth=_webdav_auth(cfg),
                verify=bool(cfg.get("verify_tls", True)), timeout=30,
            )
        except requests.RequestException as e:
            raise BackupError(f"WebDAV 连接失败：{e}")
        if r.status_code in (200, 201, 204, 301, 302, 405):
            continue
        if r.status_code in (401, 403):
            raise BackupError(f"WebDAV 认证失败或无权限（HTTP {r.status_code}）")
        if r.status_code == 409:
            # 父目录尚未就绪，继续按层级创建通常已足够；409 视为目录问题
            raise BackupError("WebDAV 父目录不存在或无法创建（HTTP 409）")
        raise BackupError(f"WebDAV 创建目录失败（HTTP {r.status_code}）")


def _webdav_upload(cfg, filename, data):
    _webdav_ensure_dir(cfg)
    url = _webdav_url(cfg, filename)
    try:
        r = requests.put(
            url, data=data, auth=_webdav_auth(cfg),
            verify=bool(cfg.get("verify_tls", True)), timeout=180,
        )
    except requests.RequestException as e:
        raise BackupError(f"WebDAV 上传失败：{e}")
    if r.status_code not in (200, 201, 202, 204):
        raise BackupError(f"WebDAV 上传失败（HTTP {r.status_code}）")
    return url


def _webdav_get(cfg, url):
    try:
        r = requests.get(
            url, auth=_webdav_auth(cfg),
            verify=bool(cfg.get("verify_tls", True)), timeout=180,
        )
    except requests.RequestException as e:
        raise BackupError(f"WebDAV 下载失败：{e}")
    if r.status_code != 200:
        raise BackupError(f"WebDAV 下载失败（HTTP {r.status_code}）")
    return r.content


def _webdav_delete(cfg, url):
    try:
        requests.delete(
            url, auth=_webdav_auth(cfg),
            verify=bool(cfg.get("verify_tls", True)), timeout=60,
        )
    except requests.RequestException:
        pass


def _s3_client(cfg):
    try:
        import boto3
        from botocore.config import Config
    except Exception as e:
        raise BackupError(f"缺少 S3 依赖 boto3：{e}")
    kwargs = {
        "service_name": "s3",
        "aws_access_key_id": cfg.get("access_key") or None,
        "aws_secret_access_key": cfg.get("secret_key") or None,
        "config": Config(
            signature_version="s3v4",
            s3={"addressing_style": "path" if cfg.get("path_style") else "auto"},
            connect_timeout=10,
            read_timeout=180,
            retries={"max_attempts": 2},
        ),
    }
    if cfg.get("region"):
        kwargs["region_name"] = cfg["region"]
    if cfg.get("endpoint_url"):
        kwargs["endpoint_url"] = cfg["endpoint_url"]
    return boto3.client(**kwargs)


def _s3_key(cfg, filename):
    prefix = (cfg.get("prefix") or "").strip("/")
    return (prefix + "/" if prefix else "") + filename


def _s3_upload(cfg, filename, data):
    key = _s3_key(cfg, filename)
    try:
        _s3_client(cfg).put_object(
            Bucket=cfg["bucket"], Key=key, Body=data,
            ContentType="application/octet-stream",
        )
    except Exception as e:
        raise BackupError(f"S3 上传失败：{e}")
    return key


def _s3_get(cfg, key):
    try:
        obj = _s3_client(cfg).get_object(Bucket=cfg["bucket"], Key=key)
        return obj["Body"].read()
    except Exception as e:
        raise BackupError(f"S3 下载失败：{e}")


def _s3_delete(cfg, key):
    try:
        _s3_client(cfg).delete_object(Bucket=cfg["bucket"], Key=key)
    except Exception:
        pass


def upload_to_destination(dest_row, filename, data):
    cfg = _decode_config(dest_row)
    dtype = dest_row["type"]
    if dtype == "local":
        directory = cfg["directory"]
        os.makedirs(directory, exist_ok=True)
        final = os.path.join(directory, filename)
        if not os.path.normpath(final).startswith(base.LOCAL_ROOT.rstrip("/") + "/"):
            raise BackupError("本地备份路径非法")
        tmp = final + ".tmp-" + uuid.uuid4().hex[:6]
        with open(tmp, "wb") as f:
            f.write(data)
        os.chmod(tmp, 0o600)
        os.replace(tmp, final)
        return final
    if dtype == "webdav":
        return _webdav_upload(cfg, filename, data)
    if dtype == "s3":
        return _s3_upload(cfg, filename, data)
    raise BackupError("不支持的存储类型")


def upload_file_to_destination(dest_row, filename, file_path):
    """流式/文件方式上传，避免完整包（附件）被整体读入内存。"""
    cfg = _decode_config(dest_row)
    dtype = dest_row["type"]
    if dtype == "local":
        directory = cfg["directory"]
        os.makedirs(directory, exist_ok=True)
        final = os.path.join(directory, filename)
        if not os.path.normpath(final).startswith(base.LOCAL_ROOT.rstrip("/") + "/"):
            raise BackupError("本地备份路径非法")
        tmp = final + ".tmp-" + uuid.uuid4().hex[:6]
        try:
            shutil.copyfile(file_path, tmp)
            os.chmod(tmp, 0o600)
            os.replace(tmp, final)
        finally:
            try:
                if os.path.exists(tmp):
                    os.unlink(tmp)
            except OSError:
                pass
        return final
    if dtype == "webdav":
        _webdav_ensure_dir(cfg)
        url = _webdav_url(cfg, filename)
        size = os.path.getsize(file_path)
        try:
            with open(file_path, "rb") as f:
                r = requests.put(
                    url, data=f, headers={"Content-Length": str(size)},
                    auth=_webdav_auth(cfg),
                    verify=bool(cfg.get("verify_tls", True)), timeout=(15, 600),
                )
        except requests.RequestException as e:
            raise BackupError(f"WebDAV 上传失败：{e}")
        if r.status_code not in (200, 201, 202, 204):
            raise BackupError(f"WebDAV 上传失败（HTTP {r.status_code}）")
        return url
    if dtype == "s3":
        key = _s3_key(cfg, filename)
        try:
            _s3_client(cfg).upload_file(
                file_path, cfg["bucket"], key,
                ExtraArgs={"ContentType": "application/octet-stream"},
            )
        except Exception as e:
            raise BackupError(f"S3 上传失败：{e}")
        return key
    raise BackupError("不支持的存储类型")


def _webdav_propfind_size(cfg, url):
    body = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<d:propfind xmlns:d="DAV:"><d:prop><d:getcontentlength/></d:prop></d:propfind>'
    )
    r = requests.request(
        "PROPFIND", url, auth=_webdav_auth(cfg),
        verify=bool(cfg.get("verify_tls", True)),
        headers={
            "Depth": "0", "Content-Type": "application/xml; charset=utf-8",
            # 避免 Apache mod_deflate 对 XML 响应压缩后丢失长度信息
            "Accept-Encoding": "identity",
        },
        data=body, timeout=(10, 30),
    )
    try:
        if r.status_code != 207:
            return None
        root = ET.fromstring(r.content)
        for el in root.iter():
            if el.tag.rsplit("}", 1)[-1].lower() == "getcontentlength":
                txt = (el.text or "").strip()
                if txt.isdigit():
                    return int(txt)
    except ET.ParseError:
        return None
    finally:
        r.close()
    return None


def _webdav_remote_size(cfg, url):
    # InfiniCLOUD 等 Apache WebDAV 会对默认请求做 gzip 传输压缩：
    # HEAD 不返回 Content-Length，Range GET 也会变成 200 chunked 且无 Content-Range。
    # 显式要求 identity 后可拿到真实长度；仍不可用时用 PROPFIND 的 getcontentlength 兜底。
    identity = {"Accept-Encoding": "identity"}
    try:
        r = requests.head(
            url, auth=_webdav_auth(cfg), verify=bool(cfg.get("verify_tls", True)),
            headers=identity, timeout=(10, 30), allow_redirects=True,
        )
        if r.status_code == 200:
            cl = (r.headers.get("Content-Length") or "").strip()
            # 部分 WebDAV（如坚果云）HEAD 固定返回 Content-Length: 0，不能当作真实大小；
            # 非 0 才可信，否则用 1 字节 Range 读取 Content-Range 核对。
            if cl.isdigit() and int(cl) > 0:
                return int(cl)
        r = requests.get(
            url, auth=_webdav_auth(cfg), verify=bool(cfg.get("verify_tls", True)),
            headers={"Range": "bytes=0-0", "Accept-Encoding": "identity"}, timeout=(10, 30), stream=True,
        )
        try:
            if r.status_code not in (200, 206):
                raise BackupError(f"WebDAV 校验失败（HTTP {r.status_code}）")
            cr = (r.headers.get("Content-Range") or "").strip()
            if "/" in cr:
                total = cr.rsplit("/", 1)[1].strip()
                if total.isdigit():
                    return int(total)
            cl = (r.headers.get("Content-Length") or "").strip()
            if r.status_code == 200 and cl.isdigit():
                return int(cl)
        finally:
            r.close()
        prop_size = _webdav_propfind_size(cfg, url)
        if prop_size is not None:
            return prop_size
    except requests.RequestException as e:
        raise BackupError(f"WebDAV 校验失败：{e}")
    raise BackupError("WebDAV 校验失败：远端未返回文件大小")


def verify_remote_upload(dest_row, filename, remote, expected_size):
    cfg = _decode_config(dest_row)
    dtype = dest_row["type"]
    if dtype == "local":
        path = remote or os.path.join(cfg["directory"], filename)
        try:
            actual = os.path.getsize(path)
        except OSError as e:
            raise BackupError(f"本地备份校验失败：{e}")
    elif dtype == "webdav":
        url = remote or _webdav_url(cfg, filename)
        actual = _webdav_remote_size(cfg, url)
    elif dtype == "s3":
        key = remote or _s3_key(cfg, filename)
        try:
            head = _s3_client(cfg).head_object(Bucket=cfg["bucket"], Key=key)
            actual = int(head.get("ContentLength", -1))
        except Exception as e:
            raise BackupError(f"S3 校验失败：{e}")
    else:
        raise BackupError("不支持的存储类型")
    if int(expected_size) >= 0 and actual != int(expected_size):
        raise BackupError(f"远端文件大小不一致（期望 {expected_size} 字节，实际 {actual} 字节）")
    return True


def upload_file_with_retry(dest_row, filename, file_path):
    """上传后校验远端文件大小，失败自动重试。"""
    expected = os.path.getsize(file_path)
    last_err = None
    for attempt in range(1, base.UPLOAD_RETRIES + 1):
        try:
            remote = upload_file_to_destination(dest_row, filename, file_path)
            verify_remote_upload(dest_row, filename, remote, expected)
            return remote
        except Exception as e:
            last_err = e
            if attempt < base.UPLOAD_RETRIES:
                delay = min(10.0, base.UPLOAD_RETRY_DELAY * attempt)
                print(f"[backup] upload attempt {attempt}/{base.UPLOAD_RETRIES} failed for dest {dest_row['name']}: {e}; retry in {delay}s", flush=True)
                if delay > 0:
                    time.sleep(delay)
    if isinstance(last_err, BackupError):
        raise last_err
    raise BackupError(f"上传失败：{last_err}")


def fetch_to_file_from_destination(dest_row, remote_path, filename, dest_path):
    """把远端备份流式/文件复制到本地 dest_path。"""
    cfg = _decode_config(dest_row)
    dtype = dest_row["type"]
    if dtype == "local":
        path = remote_path or os.path.join(cfg["directory"], filename)
        path = os.path.normpath(path)
        if not (path.startswith(base.LOCAL_ROOT.rstrip("/") + "/") or path == base.LOCAL_ROOT):
            raise BackupError("本地备份路径非法")
        try:
            shutil.copyfile(path, dest_path)
        except FileNotFoundError:
            raise BackupError("本地备份文件不存在，可能已被清理")
        except OSError as e:
            raise BackupError(f"读取本地备份失败：{e}")
        return dest_path
    if dtype == "webdav":
        url = remote_path or _webdav_url(cfg, filename)
        try:
            with requests.get(
                url, auth=_webdav_auth(cfg),
                verify=bool(cfg.get("verify_tls", True)),
                timeout=(15, 600), stream=True,
            ) as r:
                if r.status_code != 200:
                    raise BackupError(f"WebDAV 下载失败（HTTP {r.status_code}）")
                with open(dest_path, "wb") as f:
                    for chunk in r.iter_content(chunk_size=1024 * 1024):
                        if chunk:
                            f.write(chunk)
        except requests.RequestException as e:
            raise BackupError(f"WebDAV 下载失败：{e}")
        return dest_path
    if dtype == "s3":
        key = remote_path or _s3_key(cfg, filename)
        try:
            _s3_client(cfg).download_file(cfg["bucket"], key, dest_path)
        except Exception as e:
            raise BackupError(f"S3 下载失败：{e}")
        return dest_path
    raise BackupError("不支持的存储类型")


def fetch_from_destination(dest_row, remote_path, filename):
    cfg = _decode_config(dest_row)
    dtype = dest_row["type"]
    if dtype == "local":
        path = remote_path or os.path.join(cfg["directory"], filename)
        path = os.path.normpath(path)
        if not (path.startswith(base.LOCAL_ROOT.rstrip("/") + "/") or path == base.LOCAL_ROOT):
            raise BackupError("本地备份路径非法")
        try:
            with open(path, "rb") as f:
                return f.read()
        except FileNotFoundError:
            raise BackupError("本地备份文件不存在，可能已被清理")
        except OSError as e:
            raise BackupError(f"读取本地备份失败：{e}")
    if dtype == "webdav":
        url = remote_path or _webdav_url(cfg, filename)
        return _webdav_get(cfg, url)
    if dtype == "s3":
        key = remote_path or _s3_key(cfg, filename)
        return _s3_get(cfg, key)
    raise BackupError("不支持的存储类型")


def delete_from_destination(dest_row, remote_path, filename):
    cfg = _decode_config(dest_row)
    dtype = dest_row["type"]
    if dtype == "local":
        path = remote_path or os.path.join(cfg["directory"], filename)
        path = os.path.normpath(path)
        if path.startswith(base.LOCAL_ROOT.rstrip("/") + "/") or path == base.LOCAL_ROOT:
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
            except OSError:
                pass
    elif dtype == "webdav":
        url = remote_path or _webdav_url(cfg, filename)
        _webdav_delete(cfg, url)
    elif dtype == "s3":
        key = remote_path or _s3_key(cfg, filename)
        _s3_delete(cfg, key)
