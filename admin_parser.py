"""解析 Vaultwarden 官方 admin 页面 HTML，转成自定义 Ant 风格后台可用的结构化数据。

不依赖第三方库，只用标准库 html.parser，Vaultwarden 升级后页面字段增减会自动跟随。
"""
import json
import re
from html.parser import HTMLParser

VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
    "meta", "param", "source", "track", "wbr",
}


class Node:
    __slots__ = ("tag", "attrs", "children", "parent", "data")

    def __init__(self, tag, attrs=None, parent=None, data=None):
        self.tag = tag
        self.attrs = attrs or {}
        self.children = []
        self.parent = parent
        self.data = data

    def classes(self):
        return set((self.attrs.get("class") or "").split())

    def text(self, skip=("script", "style", "svg")):
        if self.tag == "#text":
            return self.data or ""
        if self.tag in skip:
            return ""
        return "".join(c.text(skip) for c in self.children)


class _TreeBuilder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("#root")
        self.cur = self.root

    def handle_starttag(self, tag, attrs):
        node = Node(tag, {k.lower(): v for k, v in attrs if k}, self.cur)
        self.cur.children.append(node)
        if tag not in VOID_TAGS:
            self.cur = node

    def handle_startendtag(self, tag, attrs):
        node = Node(tag, {k.lower(): v for k, v in attrs if k}, self.cur)
        self.cur.children.append(node)

    def handle_endtag(self, tag):
        n = self.cur
        while n is not None and n.tag != tag:
            n = n.parent
        if n is not None and n.parent is not None:
            self.cur = n.parent

    def handle_data(self, data):
        self.cur.children.append(Node("#text", data=data, parent=self.cur))


def parse_html(html):
    b = _TreeBuilder()
    b.feed(html or "")
    b.close()
    return b.root


def walk(node):
    yield node
    for c in node.children:
        yield from walk(c)


def collapse(s):
    return " ".join((s or "").split())


def _clean_count(s):
    s = collapse(s)
    m = re.match(r"^Amount:\s*(.+)$", s)
    if m:
        s = m.group(1).strip()
    return s


def _find(node, pred):
    for n in walk(node):
        if pred(n):
            return n
    return None


def _find_all(node, pred):
    return [n for n in walk(node) if pred(n)]


def _attr(node, name):
    return node.attrs.get(name, "") if node else ""


# ---------------- 设置页面 ----------------

def parse_settings(html, include_secret_values=False):
    root = parse_html(html)
    form = _find(root, lambda n: n.tag == "form" and n.attrs.get("id") == "config-form")
    if form is None:
        raise ValueError("config-form not found in admin page")

    titles = {}
    for n in walk(form):
        if n.tag == "button":
            target = n.attrs.get("data-bs-target", "")
            if target.startswith("#g_"):
                titles[target[3:]] = collapse(n.text())

    groups = []
    seen = set()
    for n in walk(form):
        nid = n.attrs.get("id", "")
        if not (nid.startswith("g_") and "card-body" in n.classes()):
            continue
        gid = nid[2:]
        if gid in seen:
            continue
        seen.add(gid)
        fields = []
        for row in walk(n):
            if row.tag != "div" or "row" not in row.classes():
                continue
            title = row.attrs.get("title", "")
            m = re.match(r"^\[([^\]]+)\]\s*(.*)$", title, re.S)
            if not m:
                continue
            key = m.group(1).strip()
            desc = collapse(m.group(2))
            inp = None
            for cand in walk(row):
                if cand.tag in ("input", "select", "textarea"):
                    if gid == "readonly" or cand.attrs.get("name"):
                        inp = cand
                        break
            if inp is None:
                continue
            label = ""
            for cand in walk(row):
                if "col-form-label" in cand.classes():
                    label = collapse(cand.text())
                    break
            if not label:
                # 兜底：取行内第一个非空文本（跳过 Default/Show/hide）
                txt = collapse(row.text())
                label = txt[:80]
            itype = (inp.attrs.get("type") or "text").lower()
            cls = inp.classes()
            opts = []
            if inp.tag == "select":
                typ = "select"
                raw_val = ""
                for opt in walk(inp):
                    if opt.tag == "option":
                        ov = opt.attrs.get("value", collapse(opt.text()))
                        sel = "selected" in opt.attrs
                        opts.append({"value": ov, "label": collapse(opt.text()) or ov})
                        if sel:
                            raw_val = ov
            elif inp.tag == "textarea":
                typ = "textarea"
                raw_val = collapse(inp.text())
            elif itype == "checkbox" or "conf-checkbox" in cls:
                typ = "checkbox"
                raw_val = "checked" in inp.attrs
            elif "conf-number" in cls or itype == "number":
                typ = "number"
                raw_val = (inp.attrs.get("value") or "").strip()
            elif itype == "password" or "conf-password" in cls:
                typ = "password"
                raw_val = inp.attrs.get("value") or ""
            else:
                typ = "text"
                raw_val = inp.attrs.get("value") or ""

            readonly = gid == "readonly" or inp.attrs.get("readonly") is not None or inp.attrs.get("disabled") is not None
            field = {
                "key": key,
                "name": inp.attrs.get("name") or "",
                "label": label,
                "type": typ,
                "placeholder": "" if typ == "password" else (inp.attrs.get("placeholder") or ""),
                "description": desc,
                "readonly": readonly,
                "overridden": any(c.startswith("is-overridden-true") for c in row.classes()),
            }
            if opts:
                field["options"] = opts
            if typ == "password":
                field["has_value"] = bool(raw_val)
                field["value"] = raw_val if (include_secret_values and not readonly) else ""
            else:
                field["value"] = raw_val
            fields.append(field)
        groups.append({
            "id": gid,
            "title": titles.get(gid, gid),
            "readonly": gid == "readonly",
            "fields": fields,
        })
    return {"groups": groups}


def current_editable_config(html):
    """读取官方页面当前所有可编辑字段的原始值（含密码明文，仅服务端使用）。"""
    data = parse_settings(html, include_secret_values=True)
    out = {}
    for g in data["groups"]:
        if g["id"] in ("readonly", "database"):
            continue
        for f in g["fields"]:
            name = f.get("name")
            if not name:
                continue
            v = f.get("value")
            if f["type"] == "checkbox":
                out[name] = bool(v)
            elif f["type"] == "number":
                out[name] = int(v) if str(v).strip() not in ("", "None") else None
            else:
                out[name] = v if str(v) != "" else None
    return out


# ---------------- 用户概览页面 ----------------

ACTION_MAP = {
    "vw-remove2fa": "remove2fa",
    "vw-deauth-user": "deauth",
    "vw-delete-user": "delete",
    "vw-disable-user": "disable",
    "vw-enable-user": "enable",
    "vw-resend-user-invite": "resend_invite",
    "vw-delete-sso-user": "delete_sso",
}


def parse_users_overview(html):
    root = parse_html(html)
    table = _find(root, lambda n: n.tag == "table" and n.attrs.get("id") == "users-table")
    if table is None:
        return {}
    thead = _find(table, lambda n: n.tag == "thead")
    header_classes = []
    if thead:
        for th in walk(thead):
            if th.tag == "th":
                cls = next((c for c in th.classes() if c.startswith("vw-")), "")
                header_classes.append(cls)
    result = {}
    tbody = _find(table, lambda n: n.tag == "tbody")
    if tbody is None:
        return result
    for tr in tbody.children:
        if tr.tag != "tr":
            continue
        tds = [c for c in tr.children if c.tag == "td"]
        uuid = ""
        for n in walk(tr):
            if n.attrs.get("data-vw-user-uuid"):
                uuid = n.attrs.get("data-vw-user-uuid")
                break
        if not uuid:
            continue
        actions = set()
        orgs = []
        for n in walk(tr):
            if n.tag != "button":
                continue
            for attr, name in ACTION_MAP.items():
                if attr in n.attrs:
                    actions.add(name)
            if n.attrs.get("data-vw-org-uuid"):
                orgs.append({
                    "uuid": n.attrs.get("data-vw-org-uuid", ""),
                    "name": n.attrs.get("data-vw-org-name", ""),
                    "type": n.attrs.get("data-vw-org-type", ""),
                })
        cells = {}
        for i, td in enumerate(tds):
            hcls = header_classes[i] if i < len(header_classes) else ""
            if hcls:
                cells[hcls] = collapse(td.text())
        result[uuid] = {
            "uuid": uuid,
            "actions": sorted(actions),
            "orgs": orgs,
            "entries": _clean_count(cells.get("vw-entries", "")),
            "attachments": _clean_count(cells.get("vw-attachments", "")),
            "created_at": cells.get("vw-created-at", ""),
            "last_active": cells.get("vw-last-active", ""),
        }
    return result


# ---------------- 组织概览页面 ----------------

def parse_orgs_overview(html):
    root = parse_html(html)
    table = _find(root, lambda n: n.tag == "table" and n.attrs.get("id") == "orgs-table")
    if table is None:
        return {"headers": [], "rows": []}
    headers = []
    thead = _find(table, lambda n: n.tag == "thead")
    if thead:
        for th in walk(thead):
            if th.tag == "th":
                headers.append({
                    "class": next((c for c in th.classes() if c.startswith("vw-")), ""),
                    "label": collapse(th.text()),
                })
    rows = []
    tbody = _find(table, lambda n: n.tag == "tbody")
    if tbody is not None:
        for tr in tbody.children:
            if tr.tag != "tr":
                continue
            tds = [c for c in tr.children if c.tag == "td"]
            if not tds:
                continue
            uuid = name = billing = ""
            for n in walk(tr):
                if n.tag == "button" and "vw-delete-organization" in n.attrs:
                    uuid = n.attrs.get("data-vw-org-uuid", "")
                    name = n.attrs.get("data-vw-org-name", "")
                    billing = n.attrs.get("data-vw-billing-email", "")
                    break
            if not uuid:
                for n in walk(tr):
                    if n.attrs.get("data-vw-org-uuid"):
                        uuid = n.attrs.get("data-vw-org-uuid", "")
                        name = name or n.attrs.get("data-vw-org-name", "")
                        billing = billing or n.attrs.get("data-vw-billing-email", "")
                        break
            rows.append({
                "uuid": uuid,
                "name": name,
                "billing_email": billing,
                "cells": [collapse(td.text()) for td in tds],
            })
    return {"headers": headers, "rows": rows}


# ---------------- 诊断页面 ----------------

def parse_diagnostics(html):
    m = re.search(r'<script[^>]*id="diagnostics_json"[^>]*>(.*?)</script>', html or "", re.S)
    if not m:
        raise ValueError("diagnostics_json not found")
    return json.loads(m.group(1).strip())