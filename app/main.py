#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
GhubFreeBox — 开源项目 Release 追踪 / APK 自动下载

单文件、零第三方依赖（Python 3.8+ 标准库）。
    python3 main.py --port 28899

功能：
  * 跟踪 GitHub Release，按关键字筛选产物（如 arm64-v8a / Android）
  * HTTP(S) 代理（全局 / 项目级），支持代理基础认证
  * 每个项目保留最近 N 个版本，定时清理旧版本
  * 定时轮询 + 手动触发，SQLite 存储，Web 控制台
"""

import argparse
import base64
import fnmatch
import hashlib
import hmac
import http.client
import ipaddress
import json
import mimetypes
import os
import re
import secrets
import shutil
import socket
import sqlite3
import ssl
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

APP_NAME = "GhubFreeBox"
VERSION = "1.0.16"
UA = "%s/%s" % (APP_NAME, VERSION)

# 项目运行方式：track 自动下载并通知 / silent 自动下载但不通知 /
# monitor 仅登记版本并通知 / once 一次性任务
MODES = ("track", "silent", "monitor", "once")
MONITOR_MAX_RELEASES = 30       # 仅登记模式最多保留的版本记录数
MAX_TREE_DEPTH = 16             # 文件库最多下钻的层级，防软链环 / 异常深目录
MAX_TREE_NODES = 20000          # 单次返回的最大节点数，防一次性返回几十万节点
MAX_CONN = 24                   # 同时处理的 HTTP 连接上限（每个线程带一个 sqlite 连接）

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(BASE_DIR, "web")
DATA_DIR = os.path.abspath(os.environ.get("APP_DATA") or os.path.join(os.path.dirname(BASE_DIR), "data"))
DB_PATH = os.path.join(DATA_DIR, "app.db")

DEFAULT_SETTINGS = {
    "global_proxy": "",
    # 下载通道三选一：direct 直连 / proxy 走代理 / mirror 国内加速（默认）
    "fetch_channel": "mirror",
    # 旧字段，仅用于老库迁移后兼容读取，页面已不再写这两个
    "proxy_enabled": "0",
    "poll_interval_hours": "6",
    "cleanup_interval_hours": "24",
    "keep_versions": "2",
    "github_token": "",
    "max_concurrent": "2",
    "download_root": "",
    # 1 = 用户在面板里手动指定过下载目录，优先于部署注入的 APP_DOWNLOAD_ROOT
    "download_root_manual": "0",
    "storage_layout": "by_project",
    "feishu_webhook": "",
    "feishu_secret": "",
    # ---- 通知渠道开关与配置（全部渠道收进设置页一个下拉框，勾选框控制开关）----
    "ch_feishu_enabled": "1",
    "ch_dingtalk_enabled": "0",
    "dingtalk_webhook": "",
    "dingtalk_secret": "",
    "ch_wecom_enabled": "0",
    "wecom_webhook": "",
    "ch_ntfy_enabled": "0",
    "ntfy_url": "",                     # 完整主题地址，如 https://ntfy.sh/mytopic
    "ch_gotify_enabled": "0",
    "gotify_url": "",                   # 完整推送地址（含 token），如 https://gotify.example.com/message?token=xxx
    "ch_bark_enabled": "0",
    "bark_server": "https://api.day.app",
    "bark_key": "",                     # Bark App 推送 URL 末段那串
    "public_base_url": "",
    "access_token": "",
    # 非局域网访问时在面板顶部弹警示条；局域网访问不受打扰
    "lan_guard": "1",
    # 登录有效期（小时）：在面板输入令牌后该浏览器此期间不再询问，到期重新弹令牌框；0 = 记住这台浏览器
    "auth_session_hours": "0",
    # GitHub 下载加速（国内加速通道用 gh-proxy 这类反代）；一行一个前缀
    "mirror_mode": "always",            # 旧字段：off / fallback / always
    "mirror_prefixes": "https://gh-proxy.com/",
    # 通知标题模板，占位符见 NOTIFY_PLACEHOLDERS（只用于卡片标题，纯文本单行）
    "notify_title_template": "{project} 版本{tag} 已发布",
    # 通知正文模板，支持 Markdown 与多行；留空则该条通知只有标题
    "notify_body_template": "**更新日志**\n{changelog}",
    # 旧字段：1 = 正文附 Release 说明。已由 notify_body_template 取代，仅用于老库迁移
    "notify_include_notes": "1",
    # 日志留存：按体积（MB）或按天数，谁先到就按谁裁；0 表示该项不限
    "log_max_mb": "30",
    "log_max_days": "365",
}

_lock = threading.RLock()
_local = threading.local()
_ACTIVE = {}          # project_id -> started_at
_ACTIVE_LOCK = threading.Lock()
_POOL = None
_STOP = threading.Event()
NEXT_CLEANUP = 0
NEXT_ROUND_EVAL = 0   # 下一轮「网络健康评估」时间点（整轮只发一条汇总通知）
NEXT_RECONCILE = 0    # 下一轮「下载记录对账」时间点（DB 记的 done 文件是否还在盘上）
ROUND_MIN_SAMPLES = 4 # 参与评估的最少项目数，低于此值不判定（避免个别项目误报网络问题）
_WAL_AT = [0.0]       # 上次 WAL checkpoint 时间

# ---------- 一次性下载票据 ----------
# 面板不再把令牌拼进下载链接（悬停/右键/浏览器历史都会泄露）。
# 已登录的前端先换一张随机票，再带着票下载：60 秒有效、用一次即废、绑定目标路径。
_DL_TICKETS = {}                      # ticket -> (target, exp_ts)
_DL_TICKET_LOCK = threading.Lock()
_DL_TICKET_TTL = 60
_DL_TARGET_RE = re.compile(r"^/api/files/\d+$")
_DL_TARGET_FIXED = ("/api/backup/export", "/api/logs/export")


def make_dl_ticket(target):
    t = secrets.token_urlsafe(32)
    now = time.time()
    with _DL_TICKET_LOCK:
        for k in [k for k, v in _DL_TICKETS.items() if v[1] < now]:
            _DL_TICKETS.pop(k, None)
        _DL_TICKETS[t] = (target, now + _DL_TICKET_TTL)
    return t


def pop_dl_ticket(ticket, target):
    """校验并消费票据：不存在/过期/目标不符都算失败；成功即从池里移除（一次性）。"""
    if not ticket:
        return False
    with _DL_TICKET_LOCK:
        v = _DL_TICKETS.pop(ticket, None)
    return bool(v) and v[0] == target and v[1] >= time.time()


# --------------------------------------------------------------------------- #
# 数据库
# --------------------------------------------------------------------------- #
def db():
    conn = getattr(_local, "conn", None)
    if conn is None:
        conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA synchronous=NORMAL")
        # 自动 checkpoint 调小：页面每 4 秒轮询会不断开新读事务，
        # 默认 1000 页容易让 -wal 涨到几 MB 且迟迟折不回去
        conn.execute("PRAGMA wal_autocheckpoint=256")
        _local.conn = conn
    return conn


def q(sql, args=()):
    return [dict(r) for r in db().execute(sql, args).fetchall()]


def q1(sql, args=()):
    row = db().execute(sql, args).fetchone()
    return dict(row) if row else None


def x(sql, args=()):
    conn = db()
    cur = conn.execute(sql, args)
    conn.commit()
    return cur.lastrowid


def init_db():
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = db()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS settings(
            key TEXT PRIMARY KEY,
            value TEXT
        );
        CREATE TABLE IF NOT EXISTS projects(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            repo TEXT NOT NULL,
            platform TEXT DEFAULT 'github',
            include_kw TEXT DEFAULT '',
            exclude_kw TEXT DEFAULT '',
            keep_versions INTEGER,
            allow_prerelease INTEGER DEFAULT 0,
            proxy TEXT,
            interval_hours REAL,
            enabled INTEGER DEFAULT 1,
            etag TEXT,
            last_check_at INTEGER,
            next_check_at INTEGER,
            last_status TEXT,
            last_error TEXT,
            created_at INTEGER
        );
        CREATE TABLE IF NOT EXISTS releases(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id INTEGER NOT NULL,
            tag TEXT NOT NULL,
            name TEXT,
            published_at INTEGER,
            is_prerelease INTEGER DEFAULT 0,
            html_url TEXT,
            body TEXT,
            fetched_at INTEGER,
            UNIQUE(project_id, tag)
        );
        CREATE TABLE IF NOT EXISTS assets(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id INTEGER NOT NULL,
            release_id INTEGER NOT NULL,
            tag TEXT,
            name TEXT,
            size INTEGER DEFAULT 0,
            url TEXT,
            local_path TEXT,
            status TEXT DEFAULT 'pending',
            error TEXT,
            downloaded_at INTEGER,
            UNIQUE(release_id, name)
        );
        CREATE TABLE IF NOT EXISTS logs(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts INTEGER,
            level TEXT,
            project_id INTEGER,
            message TEXT
        );
        CREATE TABLE IF NOT EXISTS runs(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id INTEGER,
            trigger TEXT,
            started_at INTEGER,
            finished_at INTEGER,
            status TEXT,
            message TEXT,
            files INTEGER DEFAULT 0,
            bytes INTEGER DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_releases_project ON releases(project_id, published_at DESC);
        CREATE INDEX IF NOT EXISTS idx_assets_project ON assets(project_id);
        CREATE INDEX IF NOT EXISTS idx_logs_ts ON logs(ts DESC);
        """
    )
    conn.commit()
    # 轻量迁移：老库直接加列，不影响已有数据
    _ensure_column(conn, "projects", "mode", "TEXT DEFAULT 'track'")
    _ensure_column(conn, "projects", "once_files", "TEXT")
    _ensure_column(conn, "releases", "body", "TEXT")
    conn.commit()
    # 老库升级：把 proxy_enabled + mirror_mode 折算成新的「下载通道」，只折算一次
    old = {r[0]: r[1] for r in conn.execute("SELECT key, value FROM settings")}
    if old and "fetch_channel" not in old:
        has_proxy = str(old.get("proxy_enabled") or "0") == "1" and (old.get("global_proxy") or "").strip()
        if has_proxy:
            ch = "proxy"
        elif str(old.get("mirror_mode") or "") == "off" or not (old.get("mirror_prefixes") or "").strip():
            ch = "direct"
        else:
            ch = "mirror"
        conn.execute("INSERT OR REPLACE INTO settings(key, value) VALUES('fetch_channel', ?)", (ch,))
        if ch == "mirror" and not (old.get("mirror_prefixes") or "").strip():
            conn.execute("UPDATE settings SET value=? WHERE key='mirror_prefixes'",
                         (DEFAULT_SETTINGS["mirror_prefixes"],))
        conn.commit()
    for k, v in DEFAULT_SETTINGS.items():
        conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES(?, ?)", (k, v))
    # 默认标题补上「版本」二字；用户自己改过的标题模板保持原样
    conn.execute("UPDATE settings SET value=? WHERE key='notify_title_template' AND value=?",
                 (DEFAULT_SETTINGS["notify_title_template"], "{project} {tag} 已发布"))
    # 一次性迁移：标题模板只承载标题。旧版允许往模板里插 {changelog} 和换行符，
    # 结果是整段 Release 说明挤进卡片头部（纯文本还不吃 Markdown），这里收拾掉，
    # 正文说明改由 notify_body_template 控制。跑过一次就打标记，不再干预手工修改。
    if not conn.execute("SELECT 1 FROM settings WHERE key='tpl_single_line_migrated'").fetchone():
        row = conn.execute("SELECT value FROM settings WHERE key='notify_title_template'").fetchone()
        cur = (row[0] if row else "") or ""
        if "{changelog}" in cur or "\\n" in cur:
            fixed = " ".join(cur.replace("{changelog}", " ").replace("\\n", " ").split())
            conn.execute("UPDATE settings SET value=? WHERE key='notify_title_template'",
                         (fixed or DEFAULT_SETTINGS["notify_title_template"],))
        conn.execute("INSERT OR REPLACE INTO settings(key, value) VALUES('tpl_single_line_migrated', '1')")
    # 一次性迁移：正文从「开关」变成「模板」。原先关掉日志的用户，正文模板置空。
    if not conn.execute("SELECT 1 FROM settings WHERE key='body_tpl_migrated'").fetchone():
        row = conn.execute("SELECT value FROM settings WHERE key='notify_include_notes'").fetchone()
        if str((row[0] if row else "") or "1").strip() == "0":
            conn.execute("UPDATE settings SET value='' WHERE key='notify_body_template'")
        conn.execute("INSERT OR REPLACE INTO settings(key, value) VALUES('body_tpl_migrated', '1')")
    conn.commit()


def _ensure_column(conn, table, col, decl):
    """SQLite 没有 ADD COLUMN IF NOT EXISTS，先查一下再补。"""
    cols = [r[1] for r in conn.execute("PRAGMA table_info(%s)" % table)]
    if col not in cols:
        conn.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, col, decl))


def settings():
    data = {r["key"]: r["value"] for r in q("SELECT key, value FROM settings")}
    merged = dict(DEFAULT_SETTINGS)
    merged.update(data)
    # 下载目录：面板手动指定过就以数据库为准；否则由部署注入（compose/fpk 向导）。
    # 环境变量 > 数据库旧值 > <data>/downloads
    env_root = (os.environ.get("APP_DOWNLOAD_ROOT") or "").strip()
    if str(merged.get("download_root_manual") or "") == "1" and merged.get("download_root"):
        pass
    elif env_root:
        merged["download_root"] = env_root
    elif not merged.get("download_root"):
        merged["download_root"] = os.path.join(DATA_DIR, "downloads")
    merged["data_dir"] = DATA_DIR
    return merged


def set_settings(patch):
    conn = db()
    for k, v in patch.items():
        if k in DEFAULT_SETTINGS:
            conn.execute(
                "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (k, str(v)),
            )
    conn.commit()


# --------------------------------------------------------------------------- #
# 备份与恢复
# --------------------------------------------------------------------------- #
BACKUP_TABLES = ("settings", "projects", "releases", "assets")
BACKUP_MAX = 64 * 1024 * 1024


def close_thread_conn():
    conn = getattr(_local, "conn", None)
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass
        _local.conn = None


def snapshot_db(dest):
    """出一份一致的快照。

    WAL 模式下直接拷 app.db 会丢掉还没 checkpoint 的事务，所以用 VACUUM INTO，
    由 SQLite 自己保证快照一致。
    """
    if os.path.exists(dest):
        os.remove(dest)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    try:
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("VACUUM INTO ?", (dest,))
    finally:
        conn.close()
    return dest


def build_backup_zip():
    """返回 (zip 字节, 文件名)。只备份库，不含已下载的文件。"""
    tmpdir = tempfile.mkdtemp(prefix="guf-bak-")
    try:
        snap = os.path.join(tmpdir, "app.db")
        snapshot_db(snap)
        cfg = settings()
        meta = {
            "app": APP_NAME,
            "version": VERSION,
            "created_at": int(time.time()),
            "projects": q1("SELECT COUNT(*) AS c FROM projects")["c"],
            "releases": q1("SELECT COUNT(*) AS c FROM releases")["c"],
            "assets": q1("SELECT COUNT(*) AS c FROM assets WHERE status='done'")["c"],
            "storage_layout": cfg.get("storage_layout"),
            "note": "只含配置、项目与索引记录，不含已下载的安装包；换设备后重新下载或把文件搬过去即可。",
        }
        readme = (
            "GhubFreeBox 备份包\n"
            "==================\n\n"
            "app.db      SQLite 数据库快照（配置、项目、版本、产物记录）\n"
            "meta.json   备份信息（版本、时间、条目数）\n\n"
            "恢复方式：打开面板 → 设置 → 维护 →「从备份恢复」，选择本 zip 即可。\n"
            "恢复会覆盖当前所有项目与设置，服务会自动重启；旧库会在数据目录留一份 app.db.before-restore.*。\n\n"
            "注意：app.db 里的 GitHub Token、飞书 Webhook、访问令牌都是明文，请妥善保管本文件。\n"
        )
        name = "ghubfreebox-backup-%s.zip" % datetime.now().strftime("%Y%m%d-%H%M%S")
        path = os.path.join(tmpdir, name)
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(snap, "app.db")
            z.writestr("meta.json", json.dumps(meta, ensure_ascii=False, indent=2))
            z.writestr("RESTORE.txt", readme)
        with open(path, "rb") as fh:
            return fh.read(), name
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def restore_from_zip(raw):
    """校验并替换数据库，返回旧库备份文件名。调用方负责重启进程。"""
    tmpdir = tempfile.mkdtemp(prefix="guf-rst-")
    try:
        zp = os.path.join(tmpdir, "backup.zip")
        with open(zp, "wb") as fh:
            fh.write(raw)
        try:
            with zipfile.ZipFile(zp) as z:
                names = z.namelist()
                if "app.db" not in names:
                    raise ValueError("压缩包里没有 app.db，不是 GhubFreeBox 的备份")
                z.extract("app.db", tmpdir)
        except zipfile.BadZipFile:
            raise ValueError("不是有效的 zip 文件")
        new_db = os.path.join(tmpdir, "app.db")
        if os.path.getsize(new_db) < 4096:
            raise ValueError("备份里的 app.db 太小，可能已损坏")
        conn = sqlite3.connect("file:%s?mode=ro" % urllib.parse.quote(new_db, safe="/"), uri=True)
        try:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            missing = [t for t in BACKUP_TABLES if t not in tables]
            if missing:
                raise ValueError("备份缺少数据表：%s" % "、".join(missing))
            ok = conn.execute("PRAGMA quick_check").fetchone()
            if not ok or str(ok[0]).lower() != "ok":
                raise ValueError("备份数据库校验失败：%s" % (ok[0] if ok else "unknown"))
        finally:
            conn.close()

        # 落盘前先把 WAL 合回主库，否则下面删 -wal 会连带丢数据
        try:
            db().execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception:
            pass
        close_thread_conn()
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        keep = "%s.before-restore.%s" % (DB_PATH, stamp)
        if os.path.exists(DB_PATH):
            shutil.copy2(DB_PATH, keep)
        for suf in ("-wal", "-shm"):
            p = DB_PATH + suf
            if os.path.exists(p):
                os.remove(p)
        shutil.copyfile(new_db, DB_PATH)
        return os.path.basename(keep)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def schedule_restart(delay=0.8):
    """恢复后原地重启进程：execv 不改变 PID，Docker 与 fpk 下都能自愈。"""
    def _run():
        time.sleep(delay)
        try:
            sys.stdout.flush()
            os.execv(sys.executable, [sys.executable] + sys.argv)
        except Exception:
            os._exit(0)
    threading.Thread(target=_run, daemon=True, name="restore-restart").start()





# --------------------------------------------------------------------------- #
# 存放方式
# --------------------------------------------------------------------------- #
LAYOUTS = ("by_project", "flat")


def storage_layout(cfg=None):
    """by_project：根目录/<owner__repo>/<tag>/<file>；flat：全部平铺到根目录。"""
    cfg = cfg or settings()
    return "flat" if (cfg.get("storage_layout") or "").strip() == "flat" else "by_project"


def project_slug(repo, project_id=None):
    """项目目录名：只取仓库名，不带 owner（shbsky__MoviePilotTools → MoviePilotTools）。

    只有不同 owner 下存在同名仓库时，才退回 owner__repo 的老写法，
    否则两个项目会往同一个目录里写，文件互相覆盖。
    """
    repo = (repo or "").strip().strip("/")
    base = repo.rsplit("/", 1)[-1] if repo else ""
    slug = safe_name(base)
    if not slug or "/" not in repo:
        return slug
    owner = repo.rsplit("/", 1)[0]
    for row in q("SELECT id, repo FROM projects WHERE id IS NOT ?", (project_id,)):
        other = (row["repo"] or "").strip().strip("/")
        if other and other != repo and other.rsplit("/", 1)[-1] == base:
            return safe_name("%s__%s" % (owner, base))
    return slug


def asset_dest(project, tag, name, cfg, asset_id=None):
    """算出一个产物该落在哪里（不创建目录）。"""
    root = cfg["download_root"]
    fname = safe_name(name)
    if storage_layout(cfg) == "flat":
        dest = os.path.join(root, fname)
        # 同名不同产物（跨项目/跨版本）才加 tag 前缀，避免互相覆盖
        clash = q1("SELECT id FROM assets WHERE local_path=? AND id IS NOT ?", (dest, asset_id))
        if clash:
            dest = os.path.join(root, "%s__%s" % (safe_name(tag or ""), fname))
        return dest
    slug = project_slug(project["repo"], project.get("id"))
    return os.path.join(root, slug, safe_name(tag or ""), fname)


def clean_empty_dirs(root):
    root = os.path.abspath(root)
    for dirpath, _dirnames, _filenames in os.walk(root, topdown=False):
        if os.path.abspath(dirpath) == root:
            continue
        try:
            if not os.listdir(dirpath):
                os.rmdir(dirpath)
        except OSError:
            pass


def relayout_files(logf=None):
    """按当前存放方式整理已有文件：移动落盘位置并同步数据库。返回移动数量。"""
    cfg = settings()
    root = os.path.abspath(cfg["download_root"])
    rows = q(
        "SELECT a.id, a.name, a.local_path, p.id AS pid, p.repo, r.tag FROM assets a"
        " JOIN projects p ON p.id=a.project_id"
        " LEFT JOIN releases r ON r.id=a.release_id"
        " WHERE a.local_path IS NOT NULL AND a.local_path<>''"
    )
    moved = 0
    for a in rows:
        src = a["local_path"]
        if not os.path.isfile(src):
            continue
        if not os.path.abspath(src).startswith(root + os.sep):
            continue  # 不在当前下载根目录里，不碰
        dest = asset_dest({"repo": a["repo"], "id": a["pid"]}, a["tag"], a["name"], cfg, asset_id=a["id"])
        if os.path.abspath(dest) == os.path.abspath(src):
            continue
        try:
            parent = os.path.dirname(dest)
            if parent:
                os.makedirs(parent, exist_ok=True)
            if os.path.exists(dest) and os.path.getsize(dest) == os.path.getsize(src):
                os.remove(src)
            else:
                shutil.move(src, dest)
            db().execute("UPDATE assets SET local_path=? WHERE id=?", (dest, a["id"]))
            moved += 1
        except Exception as e:
            if logf:
                logf("整理 %s 失败：%s" % (a["name"], e), "warn")
    db().commit()
    # 不管往哪个方向搬，搬空的目录都要收掉：切到平铺后 <owner__repo>/<tag> 会剩一层空壳，
    # 切回分目录也一样。只删空目录，里面有东西的一律不动。
    clean_empty_dirs(root)
    return moved


def _layout_flag():
    """存放方式脏标记：无值/1 = 结构可能不对需要整理；0 = 结构与设置一致，别动文件。"""
    row = q1("SELECT value FROM settings WHERE key='layout_dirty'")
    return (row or {}).get("value") or ""


def _set_layout_flag(v):
    x("INSERT INTO settings(key, value) VALUES('layout_dirty', ?)"
      " ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(v),))


def ensure_asset_file(a):
    """懒自愈：数据库记录的路径找不到文件时，在下载根目录里按文件名搜一遍真身。

    结构漂移（恢复备份、换下载目录、老版本目录名残留等）会让记录路径失效，
    这里找到文件就搬到 asset_dest 按当前存放方式算出的位置并同步数据库。
    返回可用的本地路径；真没有就返回 None。调用方拿返回值用，别用旧路径。
    """
    path = a.get("local_path") or ""
    if path and os.path.isfile(path):
        return path
    if not path:
        return None
    cfg = settings()
    root = os.path.abspath(cfg["download_root"] or "")
    if not root or not os.path.isdir(root):
        return None
    # 记录的路径不在下载根目录里（用户手动指到别处的），不归这里管
    if not os.path.abspath(path).startswith(root + os.sep):
        return None
    fname = os.path.basename(path)
    want = a.get("size") or 0
    hit = fallback = None
    for dirpath, _dirs, files in os.walk(root):
        if fname not in files:
            continue
        cand = os.path.join(dirpath, fname)
        # 尺寸对得上才算真身，避免同名不同物；实在没有尺寸匹配的再用第一个同名兜底
        if want and os.path.getsize(cand) == want:
            hit = cand
            break
        if fallback is None:
            fallback = cand
    found = hit or fallback
    if not found:
        return None
    repo = a.get("repo") or ""
    if not repo and a.get("project_id"):
        prow = q1("SELECT repo FROM projects WHERE id=?", (a["project_id"],))
        repo = (prow or {}).get("repo") or ""
    dest = asset_dest({"repo": repo, "id": a.get("project_id")},
                      a.get("tag"), a.get("name") or fname, cfg, asset_id=a.get("id"))
    try:
        if os.path.abspath(dest) != os.path.abspath(found):
            parent = os.path.dirname(dest)
            if parent:
                os.makedirs(parent, exist_ok=True)
            if os.path.exists(dest) and os.path.getsize(dest) == os.path.getsize(found):
                os.remove(found)
            else:
                shutil.move(found, dest)
            if a.get("id"):
                db().execute("UPDATE assets SET local_path=? WHERE id=?", (dest, a["id"]))
                db().commit()
            # 只收这次搬移腾出来的目录链（沿原位置向上，空了才删），
            # 不做全树扫描，用户自建的其他空目录一律不动
            d = os.path.dirname(os.path.abspath(found))
            root_a = os.path.abspath(root)
            while d.startswith(root_a + os.sep):
                try:
                    if os.path.isdir(d) and not os.listdir(d):
                        os.rmdir(d)
                    else:
                        break
                except OSError:
                    break
                d = os.path.dirname(d)
        return dest
    except OSError:
        return found


def move_download_root(old_root, new_root, logf=None):
    """改下载目录时把已下载文件按相对路径搬过去并同步数据库，返回移动数量。"""
    if not old_root or not new_root:
        return 0
    old_root = os.path.abspath(old_root)
    new_root = os.path.abspath(new_root)
    if old_root == new_root:
        return 0
    rows = q("SELECT id, name, local_path FROM assets WHERE local_path IS NOT NULL AND local_path<>''")
    moved = 0
    for a in rows:
        src = a["local_path"]
        if not os.path.isfile(src):
            continue
        if not os.path.abspath(src).startswith(old_root + os.sep):
            continue
        dest = os.path.join(new_root, os.path.relpath(src, old_root))
        if os.path.abspath(dest) == os.path.abspath(src):
            continue
        try:
            parent = os.path.dirname(dest)
            if parent:
                os.makedirs(parent, exist_ok=True)
            if os.path.exists(dest) and os.path.getsize(dest) == os.path.getsize(src):
                os.remove(src)
            else:
                shutil.move(src, dest)
            db().execute("UPDATE assets SET local_path=? WHERE id=?", (dest, a["id"]))
            moved += 1
        except Exception as e:
            if logf:
                logf("搬移 %s 失败：%s" % (a["name"], e), "warn")
    db().commit()
    if moved:
        clean_empty_dirs(old_root)
    return moved


_LOG_TRIM_AT = [0.0]     # 上次裁剪时间，避免每条日志都做全表统计
_LOG_STATS_CACHE = [0.0, {"rows": 0, "bytes": 0}]  # 概览每 4 秒轮询，没必要每次全表 SUM


def log_stats_cached(force=False):
    """日志总量 60 秒内复用，避免每次 /api/state 都扫全表。"""
    now = time.time()
    if not force and now - _LOG_STATS_CACHE[0] < 60:
        return _LOG_STATS_CACHE[1]
    _LOG_STATS_CACHE[0] = now
    _LOG_STATS_CACHE[1] = dict(q1(
        "SELECT COUNT(*) AS rows, COALESCE(SUM(LENGTH(CAST(message AS BLOB))),0) AS bytes FROM logs"
    ) or {"rows": 0, "bytes": 0})
    return _LOG_STATS_CACHE[1]


def trim_logs(force=False):
    """按设置里的体积 / 天数裁剪日志。0 表示该项不限。

    体积用 SUM(LENGTH(CAST(message AS BLOB))) 估算（LENGTH 对 TEXT 数字符，
    换算成 BLOB 才是字节数；只算正文，索引和行头开销忽略不计），
    比逐行 count 快得多，30MB 这个量级完全够用。
    """
    now = time.time()
    # 60 秒内只裁一次；强制模式（保存设置后）不受限
    if not force and now - _LOG_TRIM_AT[0] < 60:
        return 0
    _LOG_TRIM_AT[0] = now
    cfg = settings()
    max_mb = to_int(cfg.get("log_max_mb"), 30) or 0
    max_days = to_int(cfg.get("log_max_days"), 365) or 0
    removed = 0
    try:
        if max_days > 0:
            cutoff = now_ts() - max_days * 86400
            cur = db().execute("DELETE FROM logs WHERE ts < ?", (cutoff,))
            removed += cur.rowcount or 0
        if max_mb > 0:
            budget = max_mb * 1024 * 1024
            used = q1("SELECT COALESCE(SUM(LENGTH(CAST(message AS BLOB))),0) AS b FROM logs")["b"]
            if used > budget:
                # 从最老的开始删，直到落到预算内（留 10% 余量，避免每次写入都触发）
                target = int(budget * 0.9)
                rows = q("SELECT id, LENGTH(CAST(message AS BLOB)) AS b FROM logs ORDER BY id")
                acc = used
                ids = []
                for r in rows:
                    if acc <= target:
                        break
                    # 只扣正文体积，和上面的统计口径保持一致（行头开销忽略）
                    acc -= (r["b"] or 0)
                    ids.append(r["id"])
                for i in range(0, len(ids), 500):
                    chunk = ids[i:i + 500]
                    db().execute("DELETE FROM logs WHERE id IN (%s)" % ",".join("?" * len(chunk)), chunk)
                removed += len(ids)
                # 兜底：消息极短时上面的估算可能删不动，按行数上限硬裁
                rows = q1("SELECT COUNT(*) AS c FROM logs")["c"]
                if rows > 200000:
                    db().execute("DELETE FROM logs WHERE id < (SELECT MAX(id) - 200000 FROM logs)")
        db().commit()
        _LOG_STATS_CACHE[0] = 0  # 裁剪后让概览的体积统计立即刷新
    except Exception:
        pass
    return removed


def log(msg, level="info", project_id=None):
    ts = int(time.time())
    stamp = datetime.now().strftime("%H:%M:%S")
    print("[%s] %s%s" % (stamp, "" if not project_id else "P%s " % project_id, msg), flush=True)
    try:
        x("INSERT INTO logs(ts, level, project_id, message) VALUES(?,?,?,?)", (ts, level, project_id, str(msg)))
        db().commit()
    except Exception:
        return
    try:
        trim_logs()
    except Exception:
        pass


# --------------------------------------------------------------------------- #
# 工具
# --------------------------------------------------------------------------- #
def now_ts():
    return int(time.time())


def to_int(v, default=None):
    try:
        if v is None or v == "":
            return default
        return int(float(v))
    except (TypeError, ValueError):
        return default


def parse_kw(text):
    """逗号/分号/换行 = 或；同一项里用 & 连接 = 与。

    返回 [[子条件, ...], ...]：外层任一组成立即命中，组内全部成立才命中。
    """
    groups = []
    for raw in re.split(r"[,，;；\n]+", text or ""):
        t = raw.strip()
        if not t:
            continue
        if "&" in t and not t.lower().startswith("re:"):
            parts = [p.strip() for p in t.split("&") if p.strip()]
        else:
            parts = [t]
        if parts:
            groups.append(parts)
    return groups


def kw_hit(name, kw):
    low = kw.lower()
    if low.startswith("re:"):
        try:
            return re.search(kw[3:], name, re.I) is not None
        except re.error:
            return False
    if "*" in low or "?" in low:
        return fnmatch.fnmatch(name.lower(), low)
    return low in name.lower()


def group_hit(name, group):
    return all(kw_hit(name, k) for k in group)


def asset_selected(name, include, exclude):
    if exclude and any(group_hit(name, g) for g in exclude):
        return False
    if not include:
        return True
    return any(group_hit(name, g) for g in include)


def parse_repo(text):
    """接受 owner/repo、https://github.com/owner/repo、git 地址等。"""
    s = (text or "").strip()
    if not s:
        return None
    m = re.search(r"github\.com[/:]([^/\s]+)/([^/\s#?]+)", s, re.I)
    if m:
        owner, name = m.group(1), m.group(2)
    else:
        m = re.match(r"^([\w.\-]+)/([\w.\-]+?)(?:\.git)?/?$", s)
        if not m:
            return None
        owner, name = m.group(1), m.group(2)
    name = re.sub(r"\.git$", "", name)
    if not owner or not name:
        return None
    return "%s/%s" % (owner, name)


def safe_name(s):
    s = re.sub(r"[^\w.\-+]+", "_", str(s or "").strip())
    return s.strip("._")[:120] or "x"


# ---------- 文件库：磁盘目录树（只读浏览 + 按路径删除） ----------
# 关键：所有路径都限制在下载根目录内，防止越界访问；删除操作只删磁盘文件与
# 对应 asset 记录，不动项目/版本/发布记录，订阅下次检查时按规则重新登记下载。
def file_tree_path(rel):
    """把前端传来的相对路径解析成下载根下的绝对路径，越界返回 None。"""
    root = os.path.abspath(settings()["download_root"])
    rel = str(rel or "").replace("\\", "/").strip("/")
    if rel in (".", "..") or "/../" in "/" + rel + "/" or rel.startswith("../"):
        return None
    full = os.path.abspath(os.path.join(root, rel))
    if full != root and not full.startswith(root + os.sep):
        return None
    return full


def build_file_tree():
    """扫下载根目录，返回层级结构。每个节点带 project_id（能反查到项目时）。

    只读目录元数据；深度和节点数都有上限，软链目录不展开，避免异常目录
    （软链环、几十万文件）把内存和响应体撑爆。
    """
    root = os.path.abspath(settings()["download_root"])
    if not os.path.isdir(root):
        return {"ok": True, "root": root, "name": os.path.basename(root), "children": []}

    # 反查表：项目slug -> id（按项目分目录）；asset 本地路径 -> 项目id
    slug_map = {}
    for p in q("SELECT id, repo FROM projects"):
        slug_map[project_slug(p["repo"], p["id"])] = p["id"]
    path_map = {}
    for a in q("SELECT id, project_id, local_path FROM assets WHERE local_path IS NOT NULL AND local_path<>''"):
        if a["local_path"]:
            path_map[os.path.abspath(a["local_path"])] = a["project_id"]

    # 目录 -> 项目：把每个文件所在的各级目录一次登记好。原来是对每个目录线性扫
    # 一遍 path_map，目录和文件一多就是 O(目录数 × 文件数)，大目录会明显卡。
    prefix_root = root + os.sep
    dir_pid = {}
    for fp, pid in path_map.items():
        if not fp.startswith(prefix_root):
            continue
        d = os.path.dirname(fp)
        while d.startswith(prefix_root) and d not in dir_pid:
            dir_pid[d] = pid
            parent = os.path.dirname(d)
            if parent == d:
                break
            d = parent

    budget = [MAX_TREE_NODES]

    def project_of(full, rel):
        # 精确命中 asset 路径 -> 目录（上面预算好的）-> 第一层目录名 = 项目 slug
        if full in path_map:
            return path_map[full]
        if full in dir_pid:
            return dir_pid[full]
        first = rel.split("/")[0] if rel else ""
        return slug_map.get(first)

    def node(full, rel, depth):
        if budget[0] <= 0:
            return None
        budget[0] -= 1
        is_link = os.path.islink(full)
        try:
            is_dir = os.path.isdir(full)
            st = os.stat(full)
        except OSError:
            return None
        name = os.path.basename(full) or root
        n = {
            "name": name, "path": rel, "dir": is_dir,
            "size": 0 if is_dir else int(st.st_size),
            "mtime": int(st.st_mtime),
            "pid": project_of(full, rel),
        }
        if is_dir:
            kids = []
            cut = is_link or depth >= MAX_TREE_DEPTH   # 软链目录 / 超深层级不往下走
            if not cut:
                try:
                    entries = sorted(os.listdir(full), key=lambda s: s.lower())
                except OSError:
                    entries = []
                for e in entries:
                    if e.startswith("."):
                        continue
                    child_full = os.path.join(full, e)
                    child_rel = (rel + "/" + e) if rel else e
                    c = node(child_full, child_rel, depth + 1)
                    if c:
                        kids.append(c)
                    if budget[0] <= 0:
                        cut = True
                        break
            n["children"] = kids
            # 目录自身的大小/时间由它的内容汇总（前端属性用）
            n["size"] = sum(x["size"] for x in kids)
            times = [x["mtime"] for x in kids if x.get("mtime")]
            n["mtime"] = max(times) if times else int(st.st_mtime)
            if cut:
                n["truncated"] = True
        return n

    data = node(root, "", 0)
    return {"ok": True, "root": root, "name": os.path.basename(root),
            "children": data.get("children", []) if data else []}


def delete_file_tree_path(rel):
    """按相对路径删除文件或目录，只清 asset 记录，保留项目与版本。"""
    root = os.path.abspath(settings()["download_root"])
    full = file_tree_path(rel)
    if not full:
        return {"error": "路径无效"}
    if full == root:
        return {"error": "不能删除下载根目录本身"}
    if not os.path.exists(full):
        return {"error": "路径不存在"}

    is_dir = os.path.isdir(full)
    prefix = full + os.sep
    # 找到落在被删范围内的 asset（文件本身，或目录下的所有文件）
    doomed = []
    for a in q("SELECT id, local_path FROM assets WHERE local_path IS NOT NULL AND local_path<>''"):
        ap = os.path.abspath(a["local_path"])
        if ap == full or (is_dir and ap.startswith(prefix)):
            doomed.append(a["id"])
    try:
        if is_dir:
            shutil.rmtree(full, ignore_errors=False)
        else:
            os.remove(full)
    except OSError as e:
        return {"error": "删除失败：%s" % e}
    conn = db()
    for aid in doomed:
        conn.execute("DELETE FROM assets WHERE id=?", (aid,))
    conn.commit()
    log("文件库删除：%s（%s，%d 条记录）" % (rel, "目录" if is_dir else "文件", len(doomed)), "info")
    return {"ok": True, "removed": len(doomed)}


def human_size(n):
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return ("%.0f %s" % (n, unit)) if unit == "B" else ("%.1f %s" % (n, unit))
        n /= 1024


# --------------------------------------------------------------------------- #
# 网络：代理 + 请求
# --------------------------------------------------------------------------- #
class ProxyError(Exception):
    pass


def split_proxy(proxy):
    """返回 (url_for_handler, auth_header)。支持 http://user:pass@host:port。"""
    if not proxy:
        return None, None
    p = proxy.strip()
    if not p:
        return None, None
    if p.startswith("socks"):
        raise ProxyError("暂不支持 socks5://，请改用代理软件的 HTTP 混合端口（如 http://127.0.0.1:7890）")
    if "://" not in p:
        p = "http://" + p
    u = urllib.parse.urlsplit(p)
    if u.scheme not in ("http", "https"):
        raise ProxyError("代理协议只支持 http/https")
    if not u.hostname:
        raise ProxyError("代理地址无效")
    auth = None
    if u.username:
        raw = "%s:%s" % (urllib.parse.unquote(u.username), urllib.parse.unquote(u.password or ""))
        auth = "Basic " + base64.b64encode(raw.encode()).decode()
    clean = urllib.parse.urlunsplit((u.scheme, u.hostname + (":%d" % u.port if u.port else ""), "", "", ""))
    return clean, auth


def build_opener(proxy):
    handlers = [urllib.request.ProxyHandler({})]
    clean, auth = split_proxy(proxy)
    if clean:
        handlers = [urllib.request.ProxyHandler({"http": clean, "https": clean})]
    ctx = ssl.create_default_context()
    if os.environ.get("APP_INSECURE_TLS") == "1":
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    handlers.append(urllib.request.HTTPSHandler(context=ctx))
    return urllib.request.build_opener(*handlers), auth


def http_open(url, headers=None, proxy=None, timeout=30):
    opener, pauth = build_opener(proxy)
    req = urllib.request.Request(url, headers=headers or {})
    if pauth:
        req.add_header("Proxy-Authorization", pauth)
    return opener.open(req, timeout=timeout)


MIRROR_MODES = ("off", "fallback", "always")
CHANNELS = ("direct", "proxy", "mirror")
CHANNEL_LABELS = {"direct": "直连", "proxy": "代理", "mirror": "国内加速"}
SWITCH_SPEED = 64 * 1024        # 30 秒窗口平均低于该值且备用通道可用时，直接切换通道


class AllSourcesFailed(RuntimeError):
    """主通道与备用通道全部失败：本轮剩余下载暂停，等待下次调度。"""


class SwitchSource(IOError):
    """当前源速度不达标：放弃剩余重试，直接切换下一个下载源。"""
MIRROR_PRESETS = [
    ("gh-proxy.com", "https://gh-proxy.com/"),
    ("ghfast.top", "https://ghfast.top/"),
    ("ghproxy.net", "https://ghproxy.net/"),
]


def mirror_list(cfg=None):
    """把设置里的多行前缀解析成列表。逗号、分号也能当分隔符。"""
    cfg = cfg or settings()
    raw = str(cfg.get("mirror_prefixes") or "")
    for sep in (",", "，", ";", "；"):
        raw = raw.replace(sep, "\n")
    out = []
    for line in raw.splitlines():
        p = " ".join(line.split()).strip()
        if not p or p.startswith("#") or not p.lower().startswith("http"):
            continue
        if not p.endswith("/"):
            p += "/"
        if p not in out:
            out.append(p)
    return out


def mirror_url(prefix, url):
    """gh-proxy 这类服务的用法是「前缀 + 原始完整 URL」。"""
    return prefix.rstrip("/") + "/" + url.lstrip("/")


def fetch_channel(cfg=None):
    """下载通道：direct 直连 / proxy 走代理 / mirror 国内加速。

    老库没有 fetch_channel，按原来的 proxy_enabled + mirror_mode 推导一次，
    保证升级后行为不变。
    """
    cfg = cfg or settings()
    v = str(cfg.get("fetch_channel") or "").strip().lower()
    if v in CHANNELS:
        return v
    if str(cfg.get("proxy_enabled") or "0") == "1" and (cfg.get("global_proxy") or "").strip():
        return "proxy"
    mode = str(cfg.get("mirror_mode") or "always").strip().lower()
    if mode == "off" or not mirror_list(cfg):
        return "direct"
    return "mirror"


def url_label(url, origin=None):
    if origin and url == origin:
        return "直连"
    try:
        return urllib.parse.urlsplit(url).netloc or url
    except Exception:
        return url


def src_label(url, origin, proxy):
    """下载源展示名：原始 GitHub 地址按是否走代理标注，镜像地址显示前缀域名。"""
    if origin and url == origin:
        if proxy:
            try:
                clean, _ = split_proxy(proxy)
                host = urllib.parse.urlsplit(clean or "").netloc
            except Exception:
                host = ""
            return "代理 %s" % host if host else "代理"
        return "直连"
    return url_label(url, origin)


# 下载源并发探测：下载前并发取每源前 256KB 测速，按连通性/速度排序。
# 见 probe_sources()。结果按「URL 集合」缓存，避免同一批文件反复探测。
_PROBE_CACHE = {}
_PROBE_CACHE_LOCK = threading.Lock()
PROBE_BYTES = 256 * 1024       # 每源探测取 256KB
PROBE_CONNECT_TIMEOUT = 8      # 8 秒内一个字节都没有 → 判淘汰
PROBE_GOOD_SPEED = 100 * 1024  # ≥100KB/s 判首选，否则备选
PROBE_CACHE_TTL = 600          # 探测结果缓存 10 分钟


def _probe_one(url, origin, headers, proxy):
    """探测单个下载源。返回 (是否可用, 速度字节/秒, 标签, 说明)。

    判据：
      - 连接/DNS/TLS 失败、非 2xx/206、8 秒零字节 → 淘汰（ok=False）
      - 拿到数据 → 按实得字节/耗时算速度
    """
    label = url_label(url, origin)
    t0 = time.monotonic()
    try:
        h = dict(headers or {})
        h["Range"] = "bytes=0-%d" % (PROBE_BYTES - 1)
        resp = http_open(url, h, proxy, timeout=PROBE_CONNECT_TIMEOUT)
        status = getattr(resp, "status", 200)
        if not (status == 206 or 200 <= status < 300):
            try:
                resp.close()
            except Exception:
                pass
            return False, 0.0, label, "HTTP %s" % status
        got = 0
        first = True
        while got < PROBE_BYTES:
            try:
                chunk = resp.read(min(64 * 1024, PROBE_BYTES - got))
            except Exception:
                break
            if not chunk:
                break
            if first:
                # 首字节耗时计入速度，慢源才不会被高估
                first = False
            got += len(chunk)
        try:
            resp.close()
        except Exception:
            pass
        elapsed = max(time.monotonic() - t0, 0.001)
        if got <= 0:
            return False, 0.0, label, "8 秒内无数据"
        speed = float(got) / elapsed
        return True, speed, label, human_size(speed) + "/s"
    except Exception as e:
        return False, 0.0, label, str(e)[:60]


def download_plan(origin, cfg=None, proxy=""):
    """下载候选链：主通道在前，另一条通道兜底（任何通道都不夹带裸直连）。

    国内加速主：镜像前缀（测速择优）→ 代理（原始地址经代理）
    代理主：代理（原始地址经代理）→ 镜像前缀
    直连主：仅原始地址，保持严格直连。
    返回 [(url, 该源使用的代理)]，镜像源的代理为空串；一条候选都拼不出返回 []。
    """
    cfg = cfg or settings()
    ch = fetch_channel(cfg)
    gp = (proxy or "").strip() or (cfg.get("global_proxy") or "").strip()
    mirrors = [mirror_url(p, origin) for p in mirror_list(cfg)]
    if ch == "mirror":
        return [(u, "") for u in mirrors] + ([(origin, gp)] if gp else [])
    if ch == "proxy":
        return ([(origin, gp)] if gp else []) + [(u, "") for u in mirrors]
    return [(origin, "")]


def probe_sources(urls, origin, proxy, logf, headers=None):
    """并发探测镜像候选源，返回 (按优先级排序的 URL 列表, 速度表)。

    候选由调用方给定（download_asset 传入候选链里的镜像地址）。顺序：
    首选（≥100KB/s，按速度降序）→ 备选（<100KB/s，按速度降序）
    → 探测失败的源（保留在最后，仍按原顺序尝试）。速度表直接返回给 download_asset 做
    停滞检测，不写全局变量，避免并发下载互相覆盖。
    """
    if not urls:
        return [], {}
    if len(urls) == 1:
        return list(urls), {}
    cache_key = "|".join(urls) + "#" + (proxy or "")
    now = time.monotonic()
    with _PROBE_CACHE_LOCK:
        cached = _PROBE_CACHE.get(cache_key)
        if cached and now - cached[0] < PROBE_CACHE_TTL:
            return list(cached[1]), dict(cached[2])

    hdrs = dict(headers or {})
    results = {}
    with ThreadPoolExecutor(max_workers=min(len(urls), 8)) as ex:
        futs = {ex.submit(_probe_one, u, origin, hdrs, proxy): u for u in urls}
        for fut, u in futs.items():
            try:
                results[u] = fut.result()
            except Exception as e:
                results[u] = (False, 0.0, url_label(u, origin), str(e)[:60])

    good, backup, dead = [], [], []
    for u in urls:
        ok, speed, label, note = results.get(u, (False, 0.0, url_label(u, origin), "无结果"))
        if not ok:
            logf("探测淘汰 %s：%s" % (label, note))
            dead.append((u, label, note))
            continue
        if speed >= PROBE_GOOD_SPEED:
            good.append((speed, u, label))
        else:
            backup.append((speed, u, label))

    good.sort(key=lambda x: -x[0])
    backup.sort(key=lambda x: -x[0])
    ordered = [x[1] for x in good] + [x[1] for x in backup] + [x[0] for x in dead]

    speeds = {}
    for speed, u, label in good + backup:
        speeds[u] = speed
    for u, label, note in dead:
        speeds[u] = 0.0

    if good:
        logf("探测完成：首选 %s（%s）" % (good[0][2], human_size(good[0][0]) + "/s"))
    elif backup:
        logf("探测完成：无高速源，最快备选 %s（%s）" % (backup[0][2], human_size(backup[0][0]) + "/s"))
    else:
        logf("探测完成：所有源均不可用，将按原顺序逐个尝试")

    with _PROBE_CACHE_LOCK:
        _PROBE_CACHE[cache_key] = (now, ordered, speeds)
    return list(ordered), dict(speeds)


def fetch_json(url, headers, proxy, timeout=30, logf=None):
    """返回 (status, payload, headers)。304 也会返回。

    极空间 → api.github.com 偶发响应体截断（IncompleteRead），整段重试最多 2 次，
    避免一次链路抖动就给项目打上「检查失败」并推通知。
    """
    for attempt in range(3):
        try:
            resp = http_open(url, headers, proxy, timeout)
            try:
                status = resp.status
                hdrs = dict(resp.headers)
                body = resp.read()
            finally:
                try:
                    resp.close()
                except Exception:
                    pass
            if status == 304:
                return 304, None, hdrs
            break
        except urllib.error.HTTPError as e:
            status = e.code
            body = e.read() if e.fp else b""
            hdrs = dict(e.headers or {})
            if status == 304:
                return 304, None, hdrs
            snippet = body[:400].decode("utf-8", "replace")
            raise RuntimeError("HTTP %s: %s" % (status, snippet))
        except http.client.IncompleteRead as e:
            if attempt < 2:
                if logf:
                    logf("接口读取中断（%s），重试 %d/2" % (str(e)[:80], attempt + 1))
                time.sleep(0.5 * (attempt + 1))
                continue
            raise RuntimeError("接口读取中断，重试 2 次仍失败：%s" % str(e)[:120])
    try:
        return status, json.loads(body.decode("utf-8")), hdrs
    except Exception:
        raise RuntimeError("接口返回非 JSON：%s" % body[:200].decode("utf-8", "replace"))


def api_fetch(url, headers, proxy="", cfg=None, timeout=30, logf=None):
    """接口查询：主通道候选逐个试，全部失败切备用通道（任何通道都不裸直连）。

    返回 (status, payload, headers)；所有候选均失败时抛出最后一个错误。
    """
    cfg = cfg or settings()
    plan = download_plan(url, cfg, proxy)
    if not plan:
        raise RuntimeError("没有可用查询通道：请配置加速前缀或代理")
    last = None
    for i, (u, p) in enumerate(plan):
        if i and logf:
            logf("接口查询切换到 %s" % src_label(u, url, p))
        try:
            return fetch_json(u, headers, p, timeout, logf)
        except Exception as e:
            last = e
    raise last


# --------------------------------------------------------------------------- #
# GitHub
# --------------------------------------------------------------------------- #
def gh_headers(token, extra=None):
    h = {
        "Accept": "application/vnd.github+json",
        "User-Agent": UA,
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        h["Authorization"] = "Bearer %s" % token
    if extra:
        h.update(extra)
    return h


def project_interval(project, cfg):
    v = project.get("interval_hours")
    if v:
        try:
            return max(0.05, float(v))
        except (TypeError, ValueError):
            pass
    try:
        return max(0.05, float(cfg.get("poll_interval_hours") or 6))
    except (TypeError, ValueError):
        return 6.0


def project_keep(project, cfg):
    v = project.get("keep_versions")
    if v is not None:
        return max(1, to_int(v, 2))
    return max(1, to_int(cfg.get("keep_versions"), 2))


def effective_proxy(project, cfg):
    """项目专用代理优先；否则只有通道选「代理」时才用全局代理。"""
    p = (project.get("proxy") or "").strip()
    if p:
        return p
    if fetch_channel(cfg) != "proxy":
        return ""
    return (cfg.get("global_proxy") or "").strip()


def upsert_release(pid, rel):
    published = rel.get("published_at") or rel.get("created_at")
    pts = 0
    if published:
        try:
            pts = int(datetime.strptime(published, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp())
        except Exception:
            pts = 0
    existing = q1("SELECT id FROM releases WHERE project_id=? AND tag=?", (pid, rel.get("tag_name")))
    if existing:
        db().execute(
            "UPDATE releases SET name=?, published_at=?, is_prerelease=?, html_url=?, body=? WHERE id=?",
            (rel.get("name") or rel.get("tag_name"), pts, 1 if rel.get("prerelease") else 0,
             rel.get("html_url"), (rel.get("body") or "")[:4000], existing["id"]),
        )
        db().commit()
        return existing["id"], False
    rid = x(
        "INSERT INTO releases(project_id, tag, name, published_at, is_prerelease, html_url, body, fetched_at)"
        " VALUES(?,?,?,?,?,?,?,?)",
        (pid, rel.get("tag_name"), rel.get("name") or rel.get("tag_name"), pts,
         1 if rel.get("prerelease") else 0, rel.get("html_url"), (rel.get("body") or "")[:4000], now_ts()),
    )
    return rid, True


# --------------------------------------------------------------------------- #
# 在线自升级
#
# 纯 Python 单文件应用没有可替换的二进制，升级等价物是「代码包」：
# zip 里带 main.py + web/*，落到 DATA_DIR/runtime/ 覆盖层。启动时若覆盖层
# 版本更高就 execv 到 runtime/main.py（PID 不变，fpk / Docker 通用）；
# fpk 覆盖安装的版本更高时自然回落程序目录的 main.py。全程不需要 root。
# --------------------------------------------------------------------------- #
UPDATE_REPO = "lelewin/GhubFreeBox"
UPDATE_API = "https://api.github.com/repos/%s/releases/latest" % UPDATE_REPO
UPDATE_RELEASES = "https://github.com/%s/releases" % UPDATE_REPO
RUNTIME_DIR = "runtime"
RUNTIME_MANIFEST = "update.json"
UPDATE_CHECK_TTL = 300           # 检查结果缓存 5 分钟，避免触发 GitHub 限流
UPDATE_MAX_BYTES = 12 * 1024 * 1024
_update_cache = {"at": 0, "data": None}
_update_lock = threading.Lock()
# 下载进度：前台轮询 /api/update/status 显示，避免长下载时界面像卡死
_update_progress = {
    "phase": "idle",     # idle / checking / downloading / verifying / installing / done / error
    "done": 0,           # 已下载字节
    "total": 0,          # 总字节（0 表示未知）
    "source": "",        # 当前使用的下载源
    "message": "",       # 补充说明
    "at": 0,             # 最后更新时间戳
}


def update_progress(phase=None, done=None, total=None, source=None, message=None):
    """更新下载进度（线程安全由 GIL 兜住，字段都是简单赋值）。"""
    if phase is not None:
        _update_progress["phase"] = phase
    if done is not None:
        _update_progress["done"] = int(done)
    if total is not None:
        _update_progress["total"] = int(total)
    if source is not None:
        _update_progress["source"] = source
    if message is not None:
        _update_progress["message"] = message
    _update_progress["at"] = now_ts()
    return dict(_update_progress)


def ver_tuple(v):
    """1.6.0 -> (1,6,0)；忽略 v 前缀和非数字尾巴，便于比较。"""
    s = str(v or "").strip().lstrip("vV")
    parts = []
    for p in s.split(".")[:4]:
        m = re.match(r"^(\d+)", p)
        parts.append(int(m.group(1)) if m else 0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def runtime_info():
    """读覆盖层版本信息；没有覆盖层返回 None。"""
    try:
        p = os.path.join(DATA_DIR, RUNTIME_DIR, RUNTIME_MANIFEST)
        if not os.path.isfile(p):
            return None
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except Exception:
        return None


def apply_overlay():
    """启动时调用：覆盖层版本更高则原地 execv 切过去（PID 不变）。"""
    info = runtime_info()
    if not info:
        return
    main_file = os.path.join(DATA_DIR, RUNTIME_DIR, "main.py")
    if not os.path.isfile(main_file):
        return
    if ver_tuple(info.get("version")) <= ver_tuple(VERSION):
        return
    try:
        log("在线升级：切换到覆盖层 v%s（当前 v%s）" % (info.get("version"), VERSION), "info")
        sys.stdout.flush()
        os.execv(sys.executable, [sys.executable, main_file] + sys.argv[1:])
    except Exception as e:
        log("切换覆盖层失败：%s" % e, "error")


def update_check(force=False):
    """查最新 Release 及其 code zip 资产；按下载通道给候选地址，失败自动换下一个。"""
    now = time.time()
    if not force and _update_cache["data"] and now - _update_cache["at"] < UPDATE_CHECK_TTL:
        return dict(_update_cache["data"])

    cfg = settings()
    headers = {"Accept": "application/vnd.github+json", "User-Agent": UA}
    tok = (cfg.get("github_token") or "").strip()
    if tok:
        headers["Authorization"] = "Bearer %s" % tok
    # 候选链：主通道在前，另一条通道兜底（绝不裸直连）；
    # 所有候选地址都带随机参数强制回源，加速服务缓存 Release 列表时会挡住新版本。
    plan = download_plan(UPDATE_API, cfg)
    stamp = str(int(time.time() * 1000))
    urls = [(u + ("&" if "?" in u else "?") + "_cb=" + stamp, p) for u, p in plan]
    headers["Cache-Control"] = "no-cache"
    headers["Pragma"] = "no-cache"
    err = "" if urls else "没有可用查询通道：请配置加速前缀或代理"
    data = None
    for i, (u, p) in enumerate(urls):
        if i == len(urls) - 1 and len(urls) > 1:
            log("检查更新：主通道不可用，切换备用通道查询", "info")
        try:
            st, obj, _ = fetch_json(u, headers, p, 15)
            if st == 200 and isinstance(obj, dict):
                data = obj
                break
            err = "HTTP %s" % st
        except Exception as e:
            err = str(e)[:160]
    if data is None:
        return {"current": VERSION, "available": False, "error": "检查失败：%s" % err}

    tag = str(data.get("tag_name") or "")
    latest = tag.lstrip("vV")
    asset = None
    for a in (data.get("assets") or []):
        n = str(a.get("name") or "")
        # 兼容两个前缀：1.0.1 起资产名改为 ghubfreebox-*，旧版本客户端仍按
        # githubusfree-* 找包，所以发布时两种命名各放一份，老客户端也能升上来。
        if re.match(r"^(ghubfreebox|githubusfree)-[\d.]+-code\.zip$", n):
            asset = a
            break
    notes = str(data.get("body") or "").strip()
    if len(notes) > 1500:
        notes = notes[:1500] + "…"
    result = {
        "current": VERSION,
        "latest": latest,
        "available": bool(asset) and ver_tuple(latest) > ver_tuple(VERSION),
        "asset": asset.get("name") if asset else "",
        "asset_size": asset.get("size") if asset else 0,
        "download_url": asset.get("browser_download_url") if asset else "",
        "sha256": (asset.get("digest") or "").split(":", 1)[-1] if asset else "",
        "published_at": data.get("published_at") or "",
        "notes": notes,
        "page_url": data.get("html_url") or UPDATE_RELEASES,
    }
    _update_cache.update(at=now, data=result)
    return dict(result)


def update_status():
    """给面板展示覆盖层状态：已装版本、是否落后于程序目录、时间；顺带带下载进度。"""
    info = runtime_info() or {}
    st = {
        "overlay_version": str(info.get("version") or ""),
        "installed_at": info.get("installed_at") or 0,
        "active": bool(info) and os.path.isfile(os.path.join(DATA_DIR, RUNTIME_DIR, "main.py")),
        "app_version": VERSION,                    # 程序目录（fpk/镜像）里的版本
    }
    st["progress"] = dict(_update_progress)
    return st


def _download_update(plan, digest, cfg, origin=""):
    """带 sha256 校验的代码包下载；主通道在前、备用通道兜底，实时上报进度。"""
    cfg = cfg or settings()
    last = ""
    for u, p in plan:
        src = src_label(u, origin, p)
        try:
            update_progress(phase="downloading", done=0, total=0, source=src,
                            message="正在从 %s 下载代码包" % src)
            resp = http_open(u, {"User-Agent": UA}, p, 60)
            total = to_int(resp.headers.get("Content-Length"), 0)
            chunks, done = [], 0
            with resp:
                while True:
                    c = resp.read(65536)
                    if not c:
                        break
                    done += len(c)
                    if done > UPDATE_MAX_BYTES:
                        raise RuntimeError("升级包超过 12MB，已中止")
                    chunks.append(c)
                    update_progress(done=done, total=total)
            raw = b"".join(chunks)
            if digest:
                got = hashlib.sha256(raw).hexdigest().lower()
                if got != digest.lower():
                    raise RuntimeError("sha256 校验不匹配（期望 %s，实际 %s）" % (digest[:12], got[:12]))
            update_progress(phase="downloading", done=done, total=total or done,
                            source=src, message="下载完成，正在校验")
            return raw
        except Exception as e:
            last = str(e)[:200]
            update_progress(message="该下载源失败：%s，切换下一个" % last[:80])
    raise RuntimeError("下载失败：%s" % last)


def update_apply():
    """下载代码包 → 校验 → 暂存 → 原子切换 → 触发重启。"""
    with _update_lock:
        try:
            update_progress(phase="checking", done=0, total=0, source="", message="正在查询最新版本")
            info = update_check(force=True)
            if info.get("error"):
                update_progress(phase="error", message=info["error"])
                return {"error": info["error"]}
            if not info.get("available"):
                update_progress(phase="idle", message="当前已是最新版本")
                return {"error": "当前已是最新版本"}
            if not info.get("download_url") or not info.get("sha256"):
                update_progress(phase="error", message="该版本未提供可用的代码包或校验值")
                return {"error": "该版本未提供可用的代码包或校验值"}

            cfg = settings()
            # 候选链：主通道在前，另一条通道兜底，均不回落直连
            plan = download_plan(info["download_url"], cfg)
            if not plan:
                msg = "没有可用下载通道：请在设置里配置加速前缀或代理"
                update_progress(phase="error", message=msg)
                return {"error": msg}
            raw = _download_update(plan, info["sha256"], cfg, info["download_url"])

            update_progress(phase="verifying", message="正在校验并解压")
            stage = os.path.join(DATA_DIR, RUNTIME_DIR + ".stage")
            target = os.path.join(DATA_DIR, RUNTIME_DIR)
            shutil.rmtree(stage, ignore_errors=True)
            os.makedirs(stage, exist_ok=True)
            try:
                with zipfile.ZipFile(__import__("io").BytesIO(raw)) as zf:
                    names = zf.namelist()
                    if "main.py" not in names or "web/index.html" not in names:
                        raise RuntimeError("升级包结构不完整（缺少 main.py 或 web/index.html）")
                    for n in names:
                        # 拒绝路径穿越与绝对路径
                        if n.startswith("/") or ".." in n.split("/") or "\\" in n:
                            raise RuntimeError("升级包含非法路径：%s" % n[:80])
                        dest = os.path.join(stage, n)
                        if n.endswith("/"):
                            os.makedirs(dest, exist_ok=True)
                            continue
                        os.makedirs(os.path.dirname(dest), exist_ok=True)
                        with zf.open(n) as src, open(dest, "wb") as out:
                            shutil.copyfileobj(src, out)
                # 版本号必须与最新 Release 一致，防止拿到错包
                with open(os.path.join(stage, "main.py"), encoding="utf-8") as f:
                    m = re.search(r'^VERSION\s*=\s*["\']([\d.]+)["\']', f.read(), re.M)
                if not m or ver_tuple(m.group(1)) != ver_tuple(info["latest"]):
                    raise RuntimeError("代码包版本与 Release 不一致，已放弃")
                with open(os.path.join(stage, RUNTIME_MANIFEST), "w", encoding="utf-8") as f:
                    json.dump({"version": info["latest"], "installed_at": now_ts(),
                               "source": info["page_url"]}, f, ensure_ascii=False)
                # 原子切换：os.rename 同分区瞬时完成，不会读到半套文件
                shutil.rmtree(target, ignore_errors=True)
                os.rename(stage, target)
            except Exception:
                shutil.rmtree(stage, ignore_errors=True)
                raise
            log("在线升级：代码包 v%s 已安装，准备重启" % info["latest"], "info")
            update_progress(phase="done", message="v%s 已安装，正在重启面板" % info["latest"])
            return {"ok": True, "version": info["latest"]}
        except Exception as e:
            update_progress(phase="error", message=str(e)[:160])
            log("在线升级失败：%s" % str(e)[:160], "error")
            return {"error": str(e)[:160]}


# --------------------------------------------------------------------------- #
# 通知（飞书自定义机器人）
# --------------------------------------------------------------------------- #
def http_post_json(url, payload, timeout=8):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST", headers={
        "Content-Type": "application/json; charset=utf-8",
        "User-Agent": UA,
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
    try:
        return json.loads(raw)
    except Exception:
        return {"raw": raw}


def feishu_sign(secret, timestamp):
    """飞书自定义机器人加签：以 "timestamp\\nsecret" 为密钥，对空串做 HmacSHA256。"""
    string_to_sign = "%s\n%s" % (timestamp, secret)
    digest = hmac.new(string_to_sign.encode("utf-8"), b"", digestmod=hashlib.sha256).digest()
    return base64.b64encode(digest).decode("utf-8")


def feishu_card(title, lines, buttons=None, template="blue"):
    elements = []
    for ln in lines:
        if ln:
            for part in split_card_text(ln):
                elements.append({"tag": "div", "text": {"tag": "lark_md", "content": part}})
    if buttons:
        elements.append({"tag": "action", "actions": [
            {"tag": "button", "text": {"tag": "plain_text", "content": label},
             "type": kind, "url": url} for label, url, kind in buttons
        ]})
    # 选了「只发标题」又没配控制台地址时 elements 会是空的，飞书不接受空数组，补一条分隔线占位
    if not elements:
        elements.append({"tag": "hr"})
    return {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True},
            "header": {"template": template, "title": {"tag": "plain_text", "content": title}},
            "elements": elements,
        },
    }


def send_feishu(cfg, title, lines, buttons=None, template="blue"):
    hook = (cfg.get("feishu_webhook") or "").strip()
    if not hook:
        return False, "未配置飞书机器人 Webhook"
    payload = feishu_card(title, lines, buttons, template)
    secret = (cfg.get("feishu_secret") or "").strip()
    if secret:
        ts = str(int(time.time()))
        payload["timestamp"] = ts
        payload["sign"] = feishu_sign(secret, ts)
    try:
        r = http_post_json(hook, payload)
    except Exception as e:
        return False, str(e)
    code = r.get("code", r.get("StatusCode"))
    if code in (0, None) and not r.get("raw"):
        return True, ""
    return False, r.get("msg") or r.get("StatusMessage") or str(r)[:200]


def to_plain(text):
    """lark_md → 纯文本：**加粗**、[文字](url)、# 标题井号都降级，保留换行。
    Bark / 部分通用 Webhook 目标不认 Markdown，推送前过一遍。"""
    out = str(text or "")
    out = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", r"\1 \2", out)
    out = out.replace("**", "").replace("__", "")
    out = re.sub(r"^#{1,6}\s*", "", out, flags=re.M)
    return out.strip()


def http_post_raw(url, data, headers=None, timeout=8):
    """通用 POST：Content-Type 由调用方决定（JSON / 表单都要发），返回解析后的 dict。
    非 2xx 由 urlopen 抛 HTTPError，调用方按异常处理。"""
    h = {"User-Agent": UA}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, method="POST", headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
    try:
        return json.loads(raw)
    except Exception:
        return {"raw": raw}


def send_bark(cfg, title, lines, buttons=None, template="blue"):
    """Bark（iOS 推送）：POST {server}/{key}。不支持 Markdown 与多按钮，
    只带一个 url 用于点击跳转；正文降级为纯文本并截到 1000 字符。"""
    key = (cfg.get("bark_key") or "").strip()
    if not key:
        return False, "未配置 Bark Key"
    server = (cfg.get("bark_server") or "https://api.day.app").strip().rstrip("/")
    url = "%s/%s" % (server, urllib.parse.quote(key, safe=""))
    body_text = to_plain("\n\n".join(ln for ln in lines if ln))[:1000]
    payload = {"title": title, "body": body_text, "group": "GhubFreeBox", "isArchive": "1"}
    if buttons:
        payload["url"] = buttons[0][1]
    try:
        r = http_post_raw(url, json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                          {"Content-Type": "application/json; charset=utf-8"})
    except Exception as e:
        return False, str(e)
    if r.get("code") == 200:
        return True, ""
    return False, r.get("message") or str(r)[:200]


def dingtalk_sign(secret, ts):
    """钉钉加签：以 secret 为密钥对 "timestamp\\nsecret" 做 HmacSHA256，base64 后必须 urlencode。"""
    string_to_sign = "%s\n%s" % (ts, secret)
    digest = hmac.new(secret.encode("utf-8"), string_to_sign.encode("utf-8"), hashlib.sha256).digest()
    return urllib.parse.quote_plus(base64.b64encode(digest).decode("utf-8"))


_ding_rate_lock = threading.Lock()
_ding_times = []            # 最近 20 次发送的时间戳，滑动窗口限流（钉钉 20 条/分钟）


def _dingtalk_throttle():
    while True:
        with _ding_rate_lock:
            now = time.time()
            if len(_ding_times) >= 20 and now - _ding_times[0] < 60:
                wait = 60 - (now - _ding_times[0]) + 0.3
            else:
                _ding_times.append(now)
                return
        time.sleep(min(wait, 30))


def send_dingtalk(cfg, title, lines, buttons=None, template="blue"):
    """钉钉自定义机器人：actionCard 保留多按钮。text 里有有限 Markdown，**粗体** 认。
    安全设置选「自定义关键词」时消息里必须含该词，否则 errcode 310000——标题模板就是关键词的落点。"""
    hook = (cfg.get("dingtalk_webhook") or "").strip()
    if not hook:
        return False, "未配置钉钉机器人 Webhook"
    _dingtalk_throttle()
    secret = (cfg.get("dingtalk_secret") or "").strip()
    if secret:
        ts = str(int(time.time() * 1000))
        hook += ("&" if "?" in hook else "?") + "timestamp=%s&sign=%s" % (ts, dingtalk_sign(secret, ts))
    text = "\n\n".join(ln for ln in lines if ln)[:6000]
    card = {"title": title, "text": text}
    if buttons:
        card["btns"] = [{"title": b[0], "actionURL": b[1]} for b in buttons[:6]]
        card["btnOrientation"] = "1"
    payload = {"msgtype": "actionCard", "actionCard": card}
    try:
        r = http_post_json(hook, payload)
    except Exception as e:
        return False, str(e)
    if r.get("errcode") == 0:
        return True, ""
    return False, r.get("errmsg") or str(r)[:200]


def send_wecom(cfg, title, lines, buttons=None, template="blue"):
    """企业微信群机器人：markdown 消息，不支持按钮，链接并入正文；内容限 4096 字节。
    没有「加签」概念，key 直接在 Webhook 地址里。"""
    hook = (cfg.get("wecom_webhook") or "").strip()
    if not hook:
        return False, "未配置企业微信机器人 Webhook"
    body_md = "\n\n".join(ln for ln in lines if ln)
    if buttons:
        # 按钮降级成文字链接（最多 4 个：控制台 + 前 3 个下载）
        body_md += "\n\n" + "\n".join("**[%s](%s)**" % (b[0], b[1]) for b in buttons[:4])
    content = ("**%s**\n\n%s" % (title, body_md)).encode("utf-8")[:4000].decode("utf-8", "ignore")
    payload = {"msgtype": "markdown", "markdown": {"content": content}}
    try:
        r = http_post_json(hook, payload)
    except Exception as e:
        return False, str(e)
    if r.get("errcode") == 0:
        return True, ""
    return False, r.get("errmsg") or str(r)[:200]


def send_hook(cfg, title, lines, buttons=None, template="blue"):
    """通用 Webhook：URL + JSON/表单 + 自定义 Header + body 模板。
    JSON 模式下占位符的值自动做 JSON 字符串转义，用户模板里的引号不会被打穿。"""
    url = (cfg.get("hook_url") or "").strip()
    if not url:
        return False, "未配置 Webhook 地址"
    body_md = "\n\n".join(ln for ln in lines if ln)
    plain = to_plain(body_md)
    first_url = buttons[0][1] if buttons else ""
    tpl = (cfg.get("hook_body") or "").strip() or '{"title":"{title}","content":"{body_text}"}'
    ctype = (cfg.get("hook_content_type") or "json").strip().lower()

    def esc(v):
        return json.dumps(str(v), ensure_ascii=False)[1:-1]

    vals = {"{title}": title, "{body}": body_md, "{body_text}": plain, "{url}": first_url}
    headers = {}
    for ln in (cfg.get("hook_headers") or "").splitlines():
        if ":" in ln:
            hk, hv = ln.split(":", 1)
            if hk.strip():
                headers[hk.strip()] = hv.strip()
    if ctype == "form":
        pairs = []
        for ln in tpl.splitlines():
            if "=" in ln:
                k, v = ln.split("=", 1)
                pairs.append((k.strip(), v))
        for k, v in vals.items():
            pairs = [(pk, pv.replace(k, str(v))) for pk, pv in pairs]
        data = urllib.parse.urlencode(pairs).encode("utf-8")
        headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
    else:
        out = tpl
        for k, v in vals.items():
            out = out.replace(k, esc(v))
        try:
            json.loads(out)
        except Exception as e:
            return False, "模板渲染后不是合法 JSON（%s），检查占位符是否写在了引号外面" % e
        data = out.encode("utf-8")
        headers.setdefault("Content-Type", "application/json; charset=utf-8")
    try:
        r = http_post_raw(url, data, headers)
    except Exception as e:
        return False, str(e)
    # 宽松判断：HTTP 2xx 已通过，body 里没有明显错误码就算成功（各家 schema 不同）
    if isinstance(r, dict) and "raw" not in r:
        code = r.get("errcode", r.get("code", r.get("errno")))
        if code is not None and code not in (0, 200):
            return False, str(r.get("errmsg") or r.get("error") or r.get("message") or r)[:200]
    return True, ""


NOTIFY_PLACEHOLDERS = [
    ("{project}", "项目名"),
    ("{tag}", "版本号"),
    ("{size}", "大小"),
    ("{date}", "发布时间"),
    ("{files}", "文件名"),
    ("{count}", "文件数"),
    ("{repo}", "仓库"),
    ("{changelog}", "更新日志"),
    ("\\n", "换行符"),
]


def iso_epoch(s):
    """GitHub 的 ISO 时间 → 秒级时间戳（前端统一按 epoch 渲染）。"""
    try:
        return int(datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp())
    except Exception:
        return 0


def fmt_time(iso):
    """GitHub 的 2026-11-28T12:34:56Z → 本地 2026-11-28 20:34。"""
    s = str(iso or "").strip()
    if not s:
        return "-"
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt.astimezone().strftime("%Y-%m-%d %H:%M")
    except Exception:
        return s[:16].replace("T", " ")


CARD_ELEM_MAX = 3500   # 飞书单个文本元素的上限保守取值，超了会被整条拒收


def split_card_text(text, limit=CARD_ELEM_MAX):
    """把长正文按行切成多块，避免单个 element 超长导致卡片发送失败。"""
    out, buf = [], ""
    for ln in str(text or "").split("\n"):
        while len(ln) > limit:
            if buf:
                out.append(buf)
                buf = ""
            out.append(ln[:limit])
            ln = ln[limit:]
        if not buf:
            buf = ln
        elif len(buf) + 1 + len(ln) > limit:
            out.append(buf)
            buf = ln
        else:
            buf = buf + "\n" + ln
    if buf:
        out.append(buf)
    return out


def clean_release_notes(raw):
    """GitHub Release 正文 → 通知卡片里可读的纯文本，完整保留、不截断。"""
    s = str(raw or "").replace("\r\n", "\n").strip()
    s = re.sub(r"<!--[\s\S]*?-->", "", s)        # HTML 注释
    s = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", s)    # 图片与徽章
    s = re.sub(r"<[^>]+>", "", s)                 # 其余 HTML 标签
    lines = []
    for ln in s.splitlines():
        ln = re.sub(r"[ \t]+", " ", ln).strip()
        if not ln or all(c in "-=*_ >|`" for c in ln):
            continue
        lines.append(ln)
    text = "\n".join(lines).strip()
    return text or "（该版本未提供更新日志）"


def release_notes(pid, tags):
    """把本次涉及的版本说明完整拼成一段正文（不含标签），不做字数与版本数限制。"""
    picked, seen = [], set()
    for t in tags:
        if t and t not in seen:
            seen.add(t)
            picked.append(t)
    if not picked:
        return ""
    parts = []
    for tag in picked:
        row = q1("SELECT body FROM releases WHERE project_id=? AND tag=?", (pid, tag))
        notes = clean_release_notes((row or {}).get("body"))
        parts.append(notes if len(picked) == 1 else "**%s**\n%s" % (tag, notes))
    return "\n\n".join(parts).strip()


def render_notify(tpl, ctx):
    """把 {project} 这类占位符替换掉；未知占位符原样保留，方便用户自己发现写错。"""
    out = str(tpl or "")
    for k, v in ctx.items():
        out = out.replace("{%s}" % k, str(v))
    # 模板里的换行符标签写成字面 \n，这里换成真正的换行；保留主动写入的换行
    out = out.replace("\\n", "\n")
    return "\n".join(" ".join(ln.split()) for ln in out.split("\n")).strip()


def render_title(tpl, ctx):
    """卡片标题只取一行。

    header 是 plain_text、空间有限，塞多行会被截断，Markdown 也不解析，
    所以这里把 {changelog} 摘掉、只留第一条非空行；正文交给 elements。
    """
    t = str(tpl or "").replace("{changelog}", " ")
    safe = {k: v for k, v in ctx.items() if k != "changelog"}
    out = render_notify(t, safe)
    for ln in out.split("\n"):
        if ln.strip():
            return ln.strip()
    return ""


def render_body(tpl, ctx):
    """正文模板渲染：保留多行与 Markdown，只做占位符替换。

    和标题不同，正文是 lark_md，换行和列表都要留着，所以不能压缩空白。
    模板里手写的字面 \\n 也认，换成真换行。
    """
    out = str(tpl or "")
    for k, v in ctx.items():
        out = out.replace("{%s}" % k, str(v))
    out = out.replace("\\n", "\n").replace("\r\n", "\n")
    lines = [ln.rstrip() for ln in out.split("\n")]
    # 去掉首尾空行，中间的空行留着（Markdown 段落靠空行）
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines)


def build_update_message(project, cfg, downloaded):
    """拼「有新包了」的卡片内容。返回 (title, lines, buttons)。"""
    base = (cfg.get("public_base_url") or "").strip().rstrip("/")
    repo = project["repo"]
    tags = []
    for d in downloaded:
        if d.get("tag") and d["tag"] not in tags:
            tags.append(d["tag"])
    total = sum(d.get("size") or 0 for d in downloaded)
    published = [d.get("published_at") for d in downloaded if d.get("published_at")]
    when = fmt_time(max(published)) if published else "-"
    notes = release_notes(project["id"], tags)

    ctx = {
        "project": project["name"],
        "repo": repo,
        "tag": "、".join(tags) if tags else "-",
        "size": human_size(total),
        "date": when,
        "count": str(len(downloaded)),
        "files": "、".join(d["name"] for d in downloaded[:3]) + ("…" if len(downloaded) > 3 else ""),
        "changelog": notes,
    }
    tpl = (cfg.get("notify_title_template") or "{project} 版本{tag} 已发布").strip()
    title = render_title(tpl, ctx) or ("%s 有新包" % project["name"])

    # 正文只有更新日志一块，由「附带更新日志」开关控制，与标题模板无关
    # 正文完全由 notify_body_template 决定：留空则该条通知只有标题
    body = render_body(cfg.get("notify_body_template"), ctx)
    lines = [body] if body else []

    buttons = []
    if base:
        buttons.append(("打开控制台", base, "default"))
        # 设了访问令牌时直链需要鉴权，聊天窗口里点不开，就不放了
        if not (cfg.get("access_token") or "").strip():
            for d in downloaded[:3]:
                label = d["name"] if len(d["name"]) <= 20 else d["name"][:19] + "…"
                buttons.append(("下载 " + label, "%s/api/files/%s" % (base, d["id"]), "primary"))
    return title, lines, buttons


def send_ntfy(cfg, title, lines, buttons=None, template="blue"):
    """ntfy：用户把完整主题地址（含 topic）填进 ntfy_url，服务端拆出 topic 后
    以 JSON 方式发到站点根路径，避免非 ASCII 标题走 Header 传输的编码坑。"""
    url = (cfg.get("ntfy_url") or "").strip()
    p = urllib.parse.urlparse(url if url.startswith("http") else "")
    if not p.netloc or not p.path.strip("/"):
        return False, "未配置 ntfy 主题地址（形如 https://ntfy.sh/mytopic）"
    payload = {
        "topic": p.path.strip("/").split("/")[0],
        "title": title[:200],
        "message": ("\n\n".join(ln for ln in lines if ln))[:4000],
        "markdown": True,
    }
    if buttons:
        payload["click"] = buttons[0][1]
    try:
        r = http_post_json("%s://%s" % (p.scheme, p.netloc), payload)
    except Exception as e:
        return False, str(e)
    if isinstance(r, dict) and r.get("id"):
        return True, ""
    return False, str(r.get("error") or r)[:200]


def send_gotify(cfg, title, lines, buttons=None, template="blue"):
    """Gotify：往 /message?token=xxx 发 JSON；Markdown 要显式声明 extras 才会渲染。"""
    url = (cfg.get("gotify_url") or "").strip()
    if not url.startswith("http"):
        return False, "未配置 Gotify 推送地址（形如 https://gotify.example.com/message?token=xxx）"
    body_md = "\n\n".join(ln for ln in lines if ln)
    if buttons:
        # Gotify 没有按钮，降级成文字链接（最多 4 个）
        body_md += "\n\n" + "\n".join("[%s](%s)" % (b[0], b[1]) for b in buttons[:4])
    payload = {
        "title": title[:300],
        "message": body_md[:4000],
        "priority": 5,
        "extras": {"client::display": {"contentType": "text/markdown"}},
    }
    try:
        r = http_post_json(url, payload)
    except Exception as e:
        return False, str(e)
    if isinstance(r, dict) and r.get("id"):
        return True, ""
    return False, str(r.get("error") or r)[:200]


NOTIFY_CHANNELS = ("feishu", "wecom", "dingtalk", "ntfy", "gotify", "bark")
NOTIFY_CHANNEL_LABELS = {"feishu": "飞书", "wecom": "企业微信", "dingtalk": "钉钉", "ntfy": "ntfy", "gotify": "Gotify", "bark": "Bark"}


def channel_enabled(cfg, ch):
    """渠道是否启用：老库没有 ch_feishu_enabled 键时，只要配了 Webhook 就当开着（兼容迁移）。"""
    if ch == "feishu":
        if str(cfg.get("ch_feishu_enabled", "1")) != "1":
            return False
        return bool((cfg.get("feishu_webhook") or "").strip())
    return str(cfg.get("ch_%s_enabled" % ch, "0")) == "1"


def send_channel(cfg, ch, title, lines, buttons=None, template="blue"):
    if ch == "feishu":
        return send_feishu(cfg, title, lines, buttons, template)
    if ch == "dingtalk":
        return send_dingtalk(cfg, title, lines, buttons, template)
    if ch == "wecom":
        return send_wecom(cfg, title, lines, buttons, template)
    if ch == "ntfy":
        return send_ntfy(cfg, title, lines, buttons, template)
    if ch == "gotify":
        return send_gotify(cfg, title, lines, buttons, template)
    if ch == "bark":
        return send_bark(cfg, title, lines, buttons, template)
    return send_hook(cfg, title, lines, buttons, template)


def notify_async(cfg, title, lines, buttons=None, template="blue", pid=None):
    """所有启用渠道并行推送，真正发请求放到后台线程，避免慢 webhook 拖住检查流程。"""
    targets = [ch for ch in NOTIFY_CHANNELS if channel_enabled(cfg, ch)]
    if not targets:
        return

    def worker():
        for ch in targets:
            try:
                ok, err = send_channel(cfg, ch, title, lines, buttons, template)
                if ok:
                    log("通知[%s]已推送：%s" % (NOTIFY_CHANNEL_LABELS[ch], title), "info", pid)
                else:
                    log("通知[%s]推送失败：%s %s" % (NOTIFY_CHANNEL_LABELS[ch], title, err), "warn", pid)
            except Exception as e:
                log("通知[%s]推送异常：%s" % (NOTIFY_CHANNEL_LABELS[ch], e), "warn", pid)

    threading.Thread(target=worker, daemon=True).start()


def notify_error_async(project, cfg, message, pid=None):
    """检查失败只写日志/数据库，不推通知。

    网络抖动、接口截断这类失败无法避免，下一次轮询会自然重试；
    失败通知除了打扰用户，并不能加速恢复，所以这里刻意留空。
    """
    return


# 网络类错误特征：命中任一即认为是「链路/网络不通」，可计入整轮网络失败。
# 只匹配网络层症状，不含 HTTP 4xx（那是配置/仓库问题，见 _is_config_error）。
_NET_ERROR_MARKERS = (
    "接口读取中断", "incompleteread", "timed out", "timeout", "超时",
    "connection", "连接", "dns", "name or service not known",
    "temporary failure", "network is unreachable", "网络不可达",
    "remote closed", "remotedisconnected", "broken pipe", "ssl", "handshake",
    "urlopen error", "gaierror", "socket error", "ehostunreach", "eai_again",
    "http 5",  # 5xx 服务端/网关错误也归网络侧
)


def is_network_error(msg):
    """错误文本是否属于网络/链路类。纯函数，便于单测。"""
    s = (msg or "").lower()
    if not s:
        return False
    # 配置类错误优先排除（即使文本里混有 connection 等词）
    if is_config_error(msg):
        return False
    return any(m in s for m in _NET_ERROR_MARKERS)


def is_config_error(msg):
    """错误文本是否属于用户配置/仓库问题——不应计入网络失败。纯函数，便于单测。"""
    s = (msg or "").lower()
    if not s:
        return False
    markers = (
        "http 400", "http 401", "http 403", "http 404", "http 422", "http 429",
        "非 json", "结构异常", "token", "令牌", "仓库不存在", "版本不一致",
        "sha256", "升级包", "项目不存在", "bad credentials", "not found",
    )
    return any(m in s for m in markers)


def round_health_summary(rows, min_samples=ROUND_MIN_SAMPLES):
    """根据一轮内各项目结果算健康摘要。纯函数，便于单测。

    rows: [{'last_status': str, 'last_error': str}, ...]
    返回 dict: total / ok / net_fail / config_fail / ratio / enough / bad
    - 成功：last_status in ('updated','none')
    - 网络失败：last_status=='error' 且 is_network_error(last_error)
    - 配置失败：last_status=='error' 且非网络（排除，不算在网络问题里）
    - bad：样本足 且 网络失败占比 > 0.5（严格大于，等于一半不算）
    """
    rows = list(rows or [])
    ok = net_fail = config_fail = 0
    for r in rows:
        st = (r.get("last_status") or "").strip()
        if st == "error":
            if is_network_error(r.get("last_error")):
                net_fail += 1
            else:
                config_fail += 1
        elif st in ("updated", "none"):
            ok += 1
    total = ok + net_fail + config_fail
    enough = total >= min_samples
    # 分母用「成功 + 网络失败」还是「全部」？按用户定稿：失败超过一半 = 网络失败数 > 参与项目一半。
    # 配置失败属于「用户的仓库/令牌自己坏了」，不该稀释网络判定，故分母只算 ok + net_fail。
    base = ok + net_fail
    ratio = (float(net_fail) / base) if base else 0.0
    bad = bool(enough and base > 0 and net_fail * 2 > base)
    return {
        "total": total, "ok": ok, "net_fail": net_fail,
        "config_fail": config_fail, "base": base, "ratio": ratio,
        "enough": enough, "bad": bad,
    }


def assess_round_health(cfg, logf=None, rows=None):
    """一轮检查结束后：统计网络失败占比，过半则只发一条系统级通知。

    每轮独立判定、不维护任何跨轮去重状态——即使连续几轮不通过也各发一条。
    rows 可注入（单测用）；未注入时从库里取最近一个轮询周期内跑过的项目。
    """
    emit = logf or (lambda m, lv="info": log(m, lv))
    if rows is None:
        try:
            hours = max(0.05, float(cfg.get("poll_interval_hours") or 6))
        except (TypeError, ValueError):
            hours = 6.0
        # 窗口取一个轮询周期再放宽一点，覆盖错峰跑完的项目；相邻窗口略重叠无妨，每轮本就独立。
        since = now_ts() - int(hours * 3600 * 1.3)
        try:
            rows = q("SELECT last_status, last_error FROM projects"
                     " WHERE enabled=1 AND last_check_at>=?", (since,))
        except Exception as e:
            emit("网络健康评估：读取项目状态失败 %s" % e, "warn")
            return None
    s = round_health_summary(rows)
    if not s["enough"]:
        emit("网络健康评估：本轮有效项目仅 %d 个（<%d），不判定" % (s["total"], ROUND_MIN_SAMPLES))
        return s
    if not s["bad"]:
        emit("网络健康评估：网络失败 %d/%d，占比未过半，正常" % (s["net_fail"], s["base"]))
        return s

    # 过半 → 只发这一条系统级通知，不逐条推送项目失败
    title = "网络不通畅，请及时检查"
    lines = [
        "本轮检查中 **%d/%d** 个项目因网络问题读取失败（超过一半）。" % (s["net_fail"], s["base"]),
        "已排除令牌失效、仓库不存在等配置类问题；判定为当前网络/链路异常。",
        "单次读取中断已自动重试，无需逐个查看项目。",
    ]
    notify_async(cfg, title, lines, None, "red")
    emit("网络健康评估：网络失败 %d/%d 过半，已发送一条系统级通知" % (s["net_fail"], s["base"]), "warn")
    return s


def download_asset(project, tag, asset, proxy, cfg, logf):
    dest = asset_dest(project, tag, asset["name"], cfg, asset_id=asset.get("id"))
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    tmp = dest + ".part"

    if os.path.exists(dest) and os.path.getsize(dest) == (asset.get("size") or 0) and asset.get("size"):
        return dest, os.path.getsize(dest), False

    logf("开始下载 %s (%s)" % (asset["name"], human_size(asset.get("size"))))
    headers = gh_headers(cfg.get("github_token"), {"Accept": "application/octet-stream"})

    # 候选链：主通道在前，另一条通道兜底（绝不夹带裸直连）；镜像候选 ≥2 时测速择优
    plan = download_plan(asset["url"], cfg, proxy)
    if not plan:
        raise RuntimeError("没有可用下载源：请配置加速前缀或代理")
    mirror_urls = [u for (u, p) in plan if not p and u != asset["url"]]
    probe_speeds = {}
    if len(mirror_urls) >= 2:
        mirror_urls, probe_speeds = probe_sources(mirror_urls, asset["url"], proxy, logf, headers)
        _it = iter(mirror_urls)
        plan = [(next(_it), p) if not p else (u, p) for (u, p) in plan]
    multi = len(plan) > 1
    last_err = None
    n_sources = len(plan)
    for si, (url, src_proxy) in enumerate(plan):
        src = src_label(url, asset["url"], src_proxy)
        if multi:
            logf("下载源：%s" % src)
        last_source = si == n_sources - 1
        tries = 3 if last_source else 2
        for attempt in range(tries):
            start_size = os.path.getsize(tmp) if os.path.exists(tmp) else 0
            # 单次尝试时限按剩余体积动态算（保底 5 分钟、上限 30 分钟），慢而稳的大文件不再被一刀切
            remaining = max(0, to_int(asset.get("size"), 0) - start_size)
            deadline = time.monotonic() + max(300.0, min(1800.0, remaining / float(64 * 1024)))
            stall_window = 30.0
            stall_bytes = 0
            stall_t0 = time.monotonic()
            # 停滞阈值：有探测速度按 20%，没有就固定 8KB/s 保底——慢但稳定的源不会被误杀
            stall_floor = max(probe_speeds.get(url, 0.0) * 0.2, 8 * 1024)
            try:
                h = dict(headers)
                resume_at = start_size
                if resume_at:
                    h["Range"] = "bytes=%d-" % resume_at
                try:
                    resp = http_open(url, h, src_proxy, timeout=60)
                except Exception as he:
                    # .part 其实已经下完整，续传时服务端会回 416：直接落盘收尾
                    if getattr(he, "code", None) == 416 and start_size \
                            and start_size == to_int(asset.get("size"), 0):
                        os.replace(tmp, dest)
                        try:
                            os.chmod(dest, 0o644)
                        except OSError:
                            pass
                        logf("下载完成 %s (%s)%s" % (asset["name"], human_size(start_size),
                                                    "" if src == "直连" else "（经 %s）" % src))
                        return dest, start_size, True
                    raise
                partial = getattr(resp, "status", 200) == 206
                if not partial:
                    resume_at = 0
                total = to_int(resp.headers.get("Content-Length"), asset.get("size") or 0)
                done = resume_at
                with open(tmp, "ab" if resume_at else "wb") as fh:
                    last_log = done
                    while True:
                        chunk = resp.read(256 * 1024)
                        if not chunk:
                            break
                        fh.write(chunk)
                        done += len(chunk)
                        now = time.monotonic()
                        # 闸门二：单次尝试时限（按剩余体积动态放宽）
                        if now >= deadline:
                            raise IOError("单次尝试超时，未下完（已下 %s）" % human_size(done))
                        # 闸门一：停滞检测——30 秒窗口内平均速度低于阈值才判慢
                        stall_bytes += len(chunk)
                        if now - stall_t0 >= stall_window:
                            rate = stall_bytes / (now - stall_t0)
                            if rate < stall_floor:
                                raise IOError("30 秒平均仅 %s/s（阈值 %s/s）" % (
                                    human_size(rate), human_size(stall_floor)))
                            if not last_source and rate < SWITCH_SPEED:
                                # 备用通道可用且当前源明显太慢：放弃剩余重试，直接切下一个源
                                raise SwitchSource("速度不达标：30 秒平均 %s/s，低于切换阈值 %s/s" % (
                                    human_size(rate), human_size(SWITCH_SPEED)))
                            stall_bytes = 0
                            stall_t0 = now
                        if done - last_log >= 8 * 1024 * 1024:
                            last_log = done
                            logf("进度 %s%s" % (human_size(done),
                                               " / " + human_size(resume_at + total) if total else ""))
                expected = resume_at + total if total else 0
                if expected and done != expected:
                    raise IOError("长度不一致 %s/%s" % (done, expected))
                os.replace(tmp, dest)
                try:
                    # 容器 umask 可能偏严，落盘后统一放开读权限，免得其它账号读不到
                    os.chmod(dest, 0o644)
                except OSError:
                    pass
                logf("下载完成 %s (%s)%s" % (asset["name"], human_size(done),
                                            "" if src == "直连" else "（经 %s）" % src))
                return dest, done, True
            except Exception as e:
                last_err = e
                # 有进展就保留 .part，下次断点续传；毫无进展则丢弃，避免卡在坏文件上
                try:
                    if os.path.exists(tmp) and os.path.getsize(tmp) <= start_size:
                        os.remove(tmp)
                except OSError:
                    pass
                if isinstance(e, SwitchSource):
                    logf("放弃该源（%s）：%s" % (src, e), "warn")
                    break
                if attempt < tries - 1:
                    logf("下载中断，重试 %d/%d（%s）：%s" % (attempt + 1, tries - 1, src, e), "warn")
                    time.sleep(1.5 * (attempt + 1))
                else:
                    if multi:
                        logf("该源放弃（%s）：%s" % (src, e), "warn")
                    else:
                        logf("连续 %d 次尝试未完成（%s）：%s" % (tries, src, e), "warn")
        if si < n_sources - 1:
            nu, np_ = plan[si + 1]
            logf("切换到下一个下载源：%s" % src_label(nu, asset["url"], np_), "warn")
    if multi:
        raise AllSourcesFailed("主通道与备用通道均下载失败：%s" % last_err)
    raise RuntimeError("下载失败：%s" % last_err)


# --------------------------------------------------------------------------- #
# 仅推通知模式：只登记版本清单 + 新版本通知，文件由用户按版本号点选后再下
# --------------------------------------------------------------------------- #
def record_releases(pid, rels, logf):
    """仅推通知模式：只登记版本记录，不登记产物、不下载文件。
    返回新增版本的信息列表，供调用方推送一次通知。"""
    news = []
    for rel in rels[:MONITOR_MAX_RELEASES]:
        _, is_new = upsert_release(pid, rel)
        if not is_new:
            continue
        tag = rel.get("tag_name") or ""
        logf("记录新版本 %s" % tag)
        news.append({
            "tag": tag,
            "name": rel.get("name") or tag,
            "published_at": rel.get("published_at") or rel.get("created_at"),
            "html_url": rel.get("html_url") or "",
        })
    return news


def build_monitor_message(project, cfg, news):
    """仅推通知模式的通知卡片：只报新版本，不带任何下载入口。"""
    base = (cfg.get("public_base_url") or "").strip().rstrip("/")
    tags = [n["tag"] for n in news[:5] if n.get("tag")]
    notes = release_notes(project["id"], [n["tag"] for n in news])
    ctx = {"project": project["name"], "repo": project["repo"],
           "tag": "、".join(tags) or "-", "count": str(len(news)),
           "date": fmt_time(news[0].get("published_at")) if news else "-",
           "changelog": notes}
    tpl = (cfg.get("notify_title_template") or "{project} 版本{tag} 已发布").strip()
    title = render_title(tpl, ctx) or ("%s 有新版本" % project["name"])
    # 正文只有更新日志一块，由「附带更新日志」开关控制，与标题模板无关
    # 正文完全由 notify_body_template 决定：留空则该条通知只有标题
    body = render_body(cfg.get("notify_body_template"), ctx)
    lines = [body] if body else []
    buttons = []
    if news and news[0].get("html_url"):
        buttons.append(("查看 Release", news[0]["html_url"], "primary"))
    if base:
        buttons.append(("打开控制台", base, "default"))
    return title, lines, buttons


def delete_asset_file(aid, logf=None):
    """彻底删除一个已下载产物：删本地文件 + 删数据库记录。

    记录一并删除，因此下次调度时该产物会被当成「没下过」重新匹配下载，
    与订阅规则保持一致（匹配得上就自动补回来）。
    """
    a = q1("SELECT * FROM assets WHERE id=?", (aid,))
    if not a:
        return {"error": "文件记录不存在"}
    # 记录路径失效时先找一下真身（可能被搬过/恢复备份后换了位置），找到才删得掉
    path = ensure_asset_file(a) or (a.get("local_path") or "")
    removed = False
    if path and os.path.isfile(path):
        try:
            os.remove(path)
            removed = True
        except OSError as e:
            return {"error": "删除文件失败：%s" % str(e)[:120]}
        # 顺手清掉空目录（平铺布局下父目录就是下载根，不能删）
        cfg = settings()
        root = cfg.get("download_root") or ""
        d = os.path.dirname(path)
        if root and os.path.abspath(d) != os.path.abspath(root) and os.path.isdir(d):
            try:
                if not os.listdir(d):
                    os.rmdir(d)
            except OSError:
                pass
    db().execute("DELETE FROM assets WHERE id=?", (aid,))
    db().commit()
    msg = "已删除文件：%s" % (a.get("name") or ("#" + str(aid)))
    log(msg, "info")
    if logf:
        logf(msg)
    return {"ok": True, "removed": removed}


def estimate_prune(pid, keep, only_files_under=None):
    """dry-run 估算：按 prune_project 同样的规则算会删几个文件、释放多少字节，不落盘不改库。"""
    rows = q(
        "SELECT r.id FROM releases r"
        " WHERE r.project_id=? AND EXISTS(SELECT 1 FROM assets a WHERE a.release_id=r.id)"
        " ORDER BY r.published_at DESC, r.id DESC",
        (pid,),
    )
    count = 0
    freed = 0
    guard = os.path.abspath(only_files_under) if only_files_under else None
    for rel in rows[keep:]:
        for a in q("SELECT local_path, size FROM assets WHERE release_id=?", (rel["id"],)):
            path = a.get("local_path")
            if path and os.path.isfile(path):
                if guard and not os.path.abspath(path).startswith(guard):
                    continue
                count += 1
                freed += a.get("size") or 0
    return count, freed


def prune_project(pid, keep, only_files_under=None, logf=None):
    """保留按发布时间最新的 keep 个版本，删除其余版本的文件与记录。返回删除文件数。"""
    rows = q(
        "SELECT r.id, r.tag, r.published_at FROM releases r"
        " WHERE r.project_id=? AND EXISTS(SELECT 1 FROM assets a WHERE a.release_id=r.id)"
        " ORDER BY r.published_at DESC, r.id DESC",
        (pid,),
    )
    removed = 0
    for rel in rows[keep:]:
        assets = q("SELECT * FROM assets WHERE release_id=?", (rel["id"],))
        dirs = set()
        for a in assets:
            path = a.get("local_path")
            if path and os.path.isfile(path):
                if only_files_under and not os.path.abspath(path).startswith(os.path.abspath(only_files_under)):
                    continue
                try:
                    os.remove(path)
                    removed += 1
                    dirs.add(os.path.dirname(path))
                except OSError:
                    pass
        guard = os.path.abspath(only_files_under) if only_files_under else None
        for d in dirs:
            if guard and os.path.abspath(d) == guard:
                continue  # 平铺模式下父目录就是下载根目录，绝不能删
            try:
                if os.path.isdir(d) and not os.listdir(d):
                    os.rmdir(d)
            except OSError:
                pass
        db().execute("DELETE FROM assets WHERE release_id=?", (rel["id"],))
        db().execute("DELETE FROM releases WHERE id=?", (rel["id"],))
        db().commit()
        if logf:
            logf("清理旧版本 %s" % rel["tag"])
    return removed


def run_project(pid, trigger="manual"):
    """拉取一个项目的 Release，下载缺失产物，并执行保留策略。"""
    with _ACTIVE_LOCK:
        if pid in _ACTIVE:
            return
        _ACTIVE[pid] = now_ts()

    started = now_ts()
    run_id = x("INSERT INTO runs(project_id, trigger, started_at, status) VALUES(?,?,?,?)",
               (pid, trigger, started, "running"))
    cfg = settings()
    files = 0
    total_bytes = 0
    status = "none"
    message = ""
    project = None
    once = False
    monitor = False
    silent = False
    downloaded = []
    monitor_news = []

    def logf(msg, level="info"):
        log(msg, level, pid)

    try:
        project = q1("SELECT * FROM projects WHERE id=?", (pid,))
        if not project:
            raise RuntimeError("项目不存在")
        repo = project["repo"]
        proxy = effective_proxy(project, cfg)
        keep = project_keep(project, cfg)
        include = parse_kw(project["include_kw"])
        exclude = parse_kw(project["exclude_kw"])
        mode = (project.get("mode") or "track").strip()
        mode = mode if mode in MODES else "track"
        once = mode == "once"
        monitor = mode == "monitor"
        silent = mode == "silent"
        once_files, once_tag = [], ""
        if once:
            # once_files 存 JSON：{"tag": "...", "files": [...]}，老格式（纯数组）也兼容
            try:
                raw = json.loads(project.get("once_files") or "null")
            except Exception:
                raw = None
            if isinstance(raw, dict):
                once_tag = str(raw.get("tag") or "").strip()
                once_files = [str(n) for n in (raw.get("files") or [])]
            elif isinstance(raw, list):
                once_files = [str(n) for n in raw]
        once_set = set(once_files)
        logf("检查 %s（通道：%s）" % (repo, CHANNEL_LABELS.get(fetch_channel(cfg), "直连")))

        url = "https://api.github.com/repos/%s/releases?per_page=30" % repo
        extra = {}
        # 仅推通知模式没有待下载产物，别让 ETag 每次都被迫失效
        unfinished = 0 if monitor else q1(
            "SELECT COUNT(*) AS c FROM assets WHERE project_id=? AND status!='done'", (pid,))["c"]
        # 手动检查、或仍有未下载成功的产物时，跳过 ETag 强制刷新
        if project.get("etag") and trigger == "schedule" and not unfinished:
            extra["If-None-Match"] = project["etag"]
        st, payload, hdrs = api_fetch(url, gh_headers(cfg.get("github_token"), extra), proxy, cfg=cfg, logf=logf)

        if st == 304:
            status = "none"
            message = "无更新（ETag 命中）"
            logf(message)
        elif monitor:
            etag = hdrs.get("ETag") or hdrs.get("Etag")
            if etag:
                db().execute("UPDATE projects SET etag=? WHERE id=?", (etag, pid))
                db().commit()
            if not isinstance(payload, list):
                raise RuntimeError("Release 接口返回结构异常")
            rels = [r for r in payload if not r.get("draft")]
            if not project.get("allow_prerelease"):
                rels = [r for r in rels if not r.get("prerelease")]
            rels.sort(key=lambda r: (r.get("published_at") or r.get("created_at") or ""), reverse=True)
            monitor_news = record_releases(pid, rels, logf)
            # 首次加入只建档，避免把历史版本一股脑推给用户
            if trigger in ("create", "once"):
                monitor_news = []
            total_rel = q1("SELECT COUNT(*) AS c FROM releases WHERE project_id=?", (pid,))["c"]
            status = "updated" if monitor_news else "none"
            message = ("发现 %d 个新版本，已推送通知（共记录 %d 个版本）" % (len(monitor_news), total_rel)
                       if monitor_news else "无新版本（共记录 %d 个版本，仅推通知）" % total_rel)
            logf(message)
        else:
            etag = hdrs.get("ETag") or hdrs.get("Etag")
            if etag:
                db().execute("UPDATE projects SET etag=? WHERE id=?", (etag, pid))
                db().commit()
            if not isinstance(payload, list):
                raise RuntimeError("Release 接口返回结构异常")
            releases = [r for r in payload if not r.get("draft")]
            if not project.get("allow_prerelease"):
                releases = [r for r in releases if not r.get("prerelease")]
            releases.sort(key=lambda r: (r.get("published_at") or r.get("created_at") or ""), reverse=True)
            if once_tag:
                # 一次性任务锁定了版本，别拿最新版的文件名去猜
                releases = [r for r in releases if (r.get("tag_name") or "") == once_tag]

            matched = []
            limit = 1 if once else keep
            for rel in releases:
                if once:
                    picked = [a for a in (rel.get("assets") or [])
                              if once_set and a.get("name") in once_set]
                else:
                    picked = [a for a in (rel.get("assets") or [])
                              if asset_selected(a.get("name", ""), include, exclude)]
                if picked:
                    matched.append((rel, picked))
                if len(matched) >= limit:
                    break

            if not matched:
                status = "none"
                kw_text = "，".join("&".join(g) for g in include) or "全部"
                if once and once_files:
                    message = "版本 %s 里没有找到指定的 %d 个文件（可能已被上游删除）" % (
                        once_tag or "最新", len(once_files))
                    logf(message, "warn")
                else:
                    if include and releases:
                        logf("关键字「%s」在 %d 个版本里没有命中任何产物，检查一下拼写"
                             % (kw_text, len(releases)), "warn")
                    message = "有 %d 个版本，但没有产物命中过滤规则（关键字：%s）" % (
                        len(releases), kw_text)
                    logf(message, "warn")
            else:
                pending = []
                # 阶段一：先把命中版本与产物全部登记，避免慢下载挡住后续版本入库
                for rel, picked in matched:
                    rid, is_new = upsert_release(pid, rel)
                    if is_new:
                        logf("发现新版本 %s" % rel.get("tag_name"))
                    for a in picked:
                        name = a.get("name")
                        row = q1("SELECT * FROM assets WHERE release_id=? AND name=?", (rid, name))
                        if not row:
                            aid = x("INSERT INTO assets(project_id, release_id, tag, name, size, url, status)"
                                    " VALUES(?,?,?,?,?,?,?)",
                                    (pid, rid, rel.get("tag_name"), name, a.get("size") or 0,
                                     a.get("browser_download_url"), "pending"))
                            row = q1("SELECT * FROM assets WHERE id=?", (aid,))
                        _lp = ensure_asset_file(row)
                        local_ok = bool(_lp) and (
                            not row.get("size") or os.path.getsize(_lp) == row["size"])
                        if local_ok:
                            continue
                        pending.append({
                            "id": row["id"],
                            "name": name,
                            "size": a.get("size") or 0,
                            "url": a.get("browser_download_url"),
                            "tag": rel.get("tag_name"),
                            "published_at": rel.get("published_at") or rel.get("created_at"),
                        })

                # 阶段二：逐个下载（断点续传）
                round_paused = False
                for item in pending:
                    try:
                        path, size, _ = download_asset(project, item["tag"], item, proxy, cfg, logf)
                        db().execute(
                            "UPDATE assets SET local_path=?, size=?, status='done', error=NULL, downloaded_at=? WHERE id=?",
                            (path, size, now_ts(), item["id"]))
                        db().commit()
                        files += 1
                        total_bytes += size
                        downloaded.append({"id": item["id"], "name": item["name"],
                                           "size": size, "tag": item["tag"],
                                           "published_at": item.get("published_at")})
                    except AllSourcesFailed as e:
                        db().execute("UPDATE assets SET status='error', error=? WHERE id=?", (str(e)[:500], item["id"]))
                        db().commit()
                        logf("%s；本轮剩余文件暂停下载，等待下次调度" % e, "warn")
                        round_paused = True
                        break
                    except Exception as e:
                        db().execute("UPDATE assets SET status='error', error=? WHERE id=?", (str(e)[:500], item["id"]))
                        db().commit()
                        logf(str(e), "error")

                # 一次性任务不参与保留策略，下完就完事
                removed = 0 if once else prune_project(pid, keep, only_files_under=cfg["download_root"], logf=logf)
                status = "updated" if files else "none"
                if once:
                    message = "一次性下载完成：%d 个文件，%s" % (files, human_size(total_bytes)) \
                        if files else "文件已在本地，无需重复下载"
                else:
                    message = "新增 %d 个文件，%s；保留 %d 个版本%s" % (
                        files, human_size(total_bytes), keep, "，清理 %d 个旧文件" % removed if removed else "")
                if round_paused:
                    message = (message + "；两种通道均不可用，本轮已暂停剩余下载") if files \
                        else "两种通道均不可用，本轮暂停，等待下次调度"

        # 下次检查时间：原定计划仍在未来就保留——手动检查只是加查一次，不打乱全局轮询节奏；
        # 已到期或被清零的（新建 / 「立即检查」会先清零），从完成时刻起重新顺延
        cur_nxt = project.get("next_check_at") or 0
        nxt = cur_nxt if cur_nxt > now_ts() else now_ts() + int(project_interval(project, cfg) * 3600)
        db().execute("UPDATE projects SET last_check_at=?, last_status=?, last_error=NULL,"
                     " next_check_at=? WHERE id=?",
                     (now_ts(), status, None if once else nxt, pid))
        db().commit()
    except Exception as e:
        status = "error"
        message = str(e)
        log(message, "error", pid)
        db().execute("UPDATE projects SET last_check_at=?, last_status='error', last_error=? WHERE id=?",
                     (now_ts(), message[:800], pid))
        db().commit()
        try:
            p = q1("SELECT * FROM projects WHERE id=?", (pid,))
            if p:
                cur_nxt = p.get("next_check_at") or 0
                nxt = cur_nxt if cur_nxt > now_ts() else now_ts() + int(project_interval(p, settings()) * 3600)
                db().execute("UPDATE projects SET next_check_at=? WHERE id=?", (nxt, pid))
                db().commit()
        except Exception:
            pass
    finally:
        with _ACTIVE_LOCK:
            _ACTIVE.pop(pid, None)
        # 一次性任务：跑完就停用，不排下一次，也不参与定时清理
        if once:
            try:
                db().execute("UPDATE projects SET enabled=0, next_check_at=NULL WHERE id=?", (pid,))
                db().commit()
            except Exception:
                pass
        db().execute("UPDATE runs SET finished_at=?, status=?, message=?, files=?, bytes=? WHERE id=?",
                     (now_ts(), status, message[:800], files, total_bytes, run_id))
        db().commit()
        # 有新包才推；失败按开关决定是否打扰。一次性下载不打扰
        try:
            if project and once:
                pass
            elif project and monitor:
                # 仅推通知：只在真的出现新版本时发一次，不下载文件、不重复打扰
                if monitor_news:
                    title, lines, buttons = build_monitor_message(project, cfg, monitor_news)
                    notify_async(cfg, title, lines, buttons, "turquoise", pid)
                elif status == "error":
                    notify_error_async(project, cfg, message, pid)
            elif project and downloaded:
                # 静默下载不通知：文件照常落盘，只是不发「新版本」卡片；出错仍按开关告警
                if not silent:
                    title, lines, buttons = build_update_message(project, cfg, downloaded)
                    notify_async(cfg, title, lines, buttons, "blue", pid)
            elif project and status == "error":
                notify_error_async(project, cfg, message, pid)
        except Exception as e:
            log("通知准备失败：%s" % e, "warn", pid)


def init_pool():
    global _POOL
    n = max(1, to_int(settings().get("max_concurrent"), 2))
    if _POOL is None or getattr(_POOL, "_max_workers", 0) != n:
        _POOL = ThreadPoolExecutor(max_workers=n, thread_name_prefix="check")


def dispatch(pid, trigger="manual"):
    init_pool()
    try:
        _POOL.submit(run_project, pid, trigger)
        return True
    except Exception as e:
        log("任务派发失败：%s" % e, "error", pid)
        return False


# --------------------------------------------------------------------------- #
# 调度器
# --------------------------------------------------------------------------- #
def scheduler_loop():
    global NEXT_CLEANUP, NEXT_ROUND_EVAL, NEXT_RECONCILE
    log("调度器已启动")
    while not _STOP.is_set():
        try:
            cfg = settings()
            init_pool()
            now = now_ts()

            rows = q("SELECT * FROM projects WHERE enabled=1")
            for p in rows:
                nxt = p.get("next_check_at")
                if nxt and nxt > now:
                    continue
                interval = int(project_interval(p, cfg) * 3600)
                db().execute("UPDATE projects SET next_check_at=? WHERE id=?", (now + interval, p["id"]))
                db().commit()
                with _ACTIVE_LOCK:
                    busy = p["id"] in _ACTIVE
                if not busy:
                    dispatch(p["id"], "schedule")

            # 整轮网络健康评估：每个轮询周期结束时统计一次，网络失败过半只发一条汇总通知。
            # 每轮独立判定，不维护跨轮状态——连续几轮不通就各发各的。
            if now >= NEXT_ROUND_EVAL:
                assess_round_health(cfg)
                try:
                    rh = max(0.05, float(cfg.get("poll_interval_hours") or 6))
                except (TypeError, ValueError):
                    rh = 6.0
                NEXT_ROUND_EVAL = now_ts() + int(rh * 3600)
                db().execute(
                    "INSERT INTO settings(key, value) VALUES('next_round_eval_at', ?)"
                    " ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(NEXT_ROUND_EVAL),))
                db().commit()

            if now >= NEXT_CLEANUP:
                cleanup_all(logf=lambda m: log(m, "info"))
                try:
                    hours = max(0.1, float(cfg.get("cleanup_interval_hours") or 24))
                except (TypeError, ValueError):
                    hours = 24.0
                NEXT_CLEANUP = now_ts() + int(hours * 3600)
                db().execute(
                    "INSERT INTO settings(key, value) VALUES('next_cleanup_at', ?)"
                    " ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(NEXT_CLEANUP),))
                db().commit()

            # 下载记录对账：DB 记了 done 但文件已不在盘上的标 missing，
            # 概览「已下载」与文件库实况保持一致。每 10 分钟一次，启动即跑。
            if now >= NEXT_RECONCILE:
                NEXT_RECONCILE = now_ts() + 600
                try:
                    reconcile_assets(cfg, logf=lambda m: log(m, "info"))
                except Exception:
                    log("下载记录对账异常：%s" % traceback.format_exc(limit=2), "error")

            # 每 5 分钟把 -wal 折回主库并截断：面板 4 秒一刷会不停新开读事务，
            # 不主动 checkpoint 的话 -wal 只涨不缩（实测停 4MB 很久不动）
            if now - _WAL_AT[0] >= 300:
                _WAL_AT[0] = now
                try:
                    db().execute("PRAGMA wal_checkpoint(TRUNCATE)")
                except Exception:
                    pass
        except Exception:
            log("调度循环异常：%s" % traceback.format_exc(limit=2), "error")
        _STOP.wait(10)


def sweep_orphans(root, max_age=86400):
    """清理过期 .part 残片与空目录。"""
    removed = 0
    if not root or not os.path.isdir(root):
        return 0
    now = time.time()
    for dirpath, _dirnames, filenames in os.walk(root):
        for f in filenames:
            if f.endswith(".part"):
                p = os.path.join(dirpath, f)
                try:
                    if now - os.path.getmtime(p) > max_age:
                        os.remove(p)
                        removed += 1
                except OSError:
                    pass
    # flat（平铺）时下载根可能就是用户自己的资料目录，子目录不归本程序管，
    # 绝不遍历删除，只清 .part 残片。
    if storage_layout() == "by_project":
        for dirpath, _dirnames, _filenames in os.walk(root, topdown=False):
            if os.path.abspath(dirpath) == os.path.abspath(root):
                continue
            try:
                if not os.listdir(dirpath):
                    os.rmdir(dirpath)
            except OSError:
                pass
    return removed


def _real_mounts():
    """真实挂载点列表（排除 overlay / 伪文件系统，供容器内判断路径落在哪个卷上）。"""
    mps = []
    try:
        with open("/proc/self/mounts") as f:
            for line in f:
                parts = line.split()
                if len(parts) < 3:
                    continue
                _dev, mp, fstype = parts[0], parts[1], parts[2]
                if fstype == "overlay" or mp == "/" or mp.startswith(("/proc", "/sys", "/dev", "/run")):
                    continue
                mps.append(mp.replace("\\040", " "))
    except OSError:
        pass
    return mps


def _in_container():
    return os.path.exists("/.dockerenv")


def reconcile_assets(cfg=None, logf=None):
    """下载记录对账：assets 表里 status='done' 但本地文件已不在盘上的，标记为 'missing'。

    让概览「已下载」的数字与磁盘实况一致——文件被手动删掉、搬走或因历史
    幽灵目录丢失的记录不再充数。只改状态不动文件；重新下载会写回 'done'。

    保守判定，只标"确定丢失"的：
      * 路径在下载根下且下载根本身可访问（能看见目录树，就是没这个文件）；
      * 或文件的父目录还存在（文件系统正常，是文件被单独删了）；
      * 或在容器里、路径不在任何真实挂载点下（容器 overlay 路径，挂载卷都有
        明确的 mount 记录；旧版默认 /downloads 这类幽灵路径归属此类，容器重建
        后文件必丢，可安全标记）。非容器环境不做这条判定——/volN 卷临时掉线
        时无法区分，宁可不标。
    """
    cfg = cfg or settings()
    root = os.path.abspath(cfg.get("download_root") or "")
    root_ok = bool(root) and os.path.isdir(root)
    if not root:
        return 0
    in_container = _in_container()
    mounts = _real_mounts() if in_container else []
    rows = q("SELECT id, local_path FROM assets"
             " WHERE status='done' AND local_path IS NOT NULL AND local_path<>''")
    gone = []
    for a in rows:
        p = os.path.abspath(a["local_path"])
        if os.path.exists(p):
            continue
        under_root = p.startswith(root + os.sep)
        if under_root and not root_ok:
            continue                      # 下载根看不见（卷掉线），宁可不标
        ghost_path = (in_container and mounts is not None
                      and not any(p == m or p.startswith(m.rstrip("/") + "/") for m in mounts))
        if under_root or os.path.isdir(os.path.dirname(p)) or ghost_path:
            gone.append(a["id"])
    if gone:
        conn = db()
        conn.executemany("UPDATE assets SET status='missing' WHERE id=?", [(i,) for i in gone])
        conn.commit()
        if logf:
            logf("下载记录对账：%d 条记录对应的文件已不在磁盘上，已标记（概览数字不再计入）" % len(gone))
    return len(gone)


def cleanup_all(logf=None):
    cfg = settings()
    total = 0
    # 仅推通知模式不落盘文件，也没有版本保留策略，别动它的记录
    for p in q("SELECT * FROM projects WHERE COALESCE(mode,'track') NOT IN ('once','monitor')"):
        keep = project_keep(p, cfg)
        try:
            total += prune_project(p["id"], keep, only_files_under=cfg["download_root"], logf=logf)
        except Exception as e:
            if logf:
                logf("清理项目 %s 失败：%s" % (p["name"], e), "error")
    try:
        total += sweep_orphans(cfg["download_root"])
    except Exception:
        pass
    # runs 只用来排障，留最近 500 条足够，别让表无限长
    try:
        db().execute("DELETE FROM runs WHERE id < (SELECT MAX(id) - 500 FROM runs)")
        db().commit()
    except Exception:
        pass
    if total and logf:
        logf("定期清理完成，删除 %d 个旧文件" % total)
    return total


# --------------------------------------------------------------------------- #
# HTTP
# --------------------------------------------------------------------------- #
def project_view(p, cfg=None):
    cfg = cfg or settings()
    stats = q1(
        "SELECT COUNT(a.id) AS assets,"
        " COALESCE(SUM(CASE WHEN a.status='done' THEN 1 ELSE 0 END),0) AS downloaded,"
        " COALESCE(SUM(CASE WHEN a.status!='done' THEN 1 ELSE 0 END),0) AS pending,"
        " COALESCE(SUM(CASE WHEN a.status='done' THEN a.size ELSE 0 END),0) AS bytes"
        " FROM assets a WHERE a.project_id=?", (p["id"],)) or {}
    v = dict(p)
    mode = (v.get("mode") or "").strip()
    v["mode"] = mode if mode in MODES else "track"
    # 版本数按 releases 表算，仅推通知模式不落盘产物也能正确显示
    v["release_count"] = q1("SELECT COUNT(*) AS c FROM releases WHERE project_id=?", (p["id"],))["c"]
    v["asset_count"] = stats.get("assets") or 0
    v["downloaded_count"] = stats.get("downloaded") or 0
    v["pending_count"] = stats.get("pending") or 0
    v["bytes"] = stats.get("bytes") or 0
    v["keep_versions_effective"] = project_keep(p, cfg)
    v["interval_effective"] = project_interval(p, cfg)
    v["running"] = p["id"] in _ACTIVE
    v["proxy_effective"] = effective_proxy(p, cfg)
    # 最新一版：优先取「已下载且有产物」的最新 release，没有下载过就退回库里最新的 release
    latest = q1(
        "SELECT r.id AS release_id, r.tag AS tag, r.name AS name, r.published_at AS at,"
        " r.html_url AS html_url FROM assets a"
        " JOIN releases r ON r.id=a.release_id"
        " WHERE a.project_id=? AND a.status='done'"
        " ORDER BY COALESCE(r.published_at,0) DESC, a.id DESC LIMIT 1", (p["id"],))
    if not latest:
        latest = q1("SELECT id AS release_id, tag, name, published_at AS at, html_url"
                    " FROM releases WHERE project_id=?"
                    " ORDER BY COALESCE(published_at,0) DESC, id DESC LIMIT 1", (p["id"],))
    latest = latest or {}
    v["latest_tag"] = latest.get("tag") or ""
    v["latest_at"] = latest.get("at") or 0
    v["latest_name"] = latest.get("name") or ""
    v["latest_html_url"] = latest.get("html_url") or ""
    v["latest_release_id"] = latest.get("release_id") or 0
    return v


# 运营商级 NAT 段（Tailscale 等 VPN 走这里），视为可信内网
_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")


def is_lan_ip(ip):
    """判断客户端 IP 是否属于局域网/VPN 可信来源。
    解析失败一律按内网处理——宁可少弹提示，不能误伤。"""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return True
    return a.is_private or a.is_loopback or a.is_link_local or a.is_unspecified or a in _CGNAT_NET


def state_payload(remote=False, https=False):
    cfg = settings()
    cfg_view = dict(cfg)
    tok = cfg_view.get("access_token") or ""
    cfg_view["access_token_set"] = bool(tok)
    cfg_view["access_token"] = ""
    tok = cfg_view.get("github_token") or ""
    cfg_view["github_token_set"] = bool(tok)
    cfg_view["github_token"] = ""
    hook = cfg_view.get("feishu_webhook") or ""
    cfg_view["feishu_webhook_set"] = bool(hook)
    cfg_view["feishu_webhook_hint"] = ("…" + hook[-6:]) if hook else ""
    cfg_view["feishu_webhook"] = ""
    cfg_view["feishu_secret_set"] = bool(cfg_view.get("feishu_secret"))
    cfg_view["feishu_secret"] = ""
    wc_hook = cfg_view.get("wecom_webhook") or ""
    cfg_view["wecom_webhook_set"] = bool(wc_hook)
    cfg_view["wecom_webhook_hint"] = ("…" + wc_hook[-6:]) if wc_hook else ""
    cfg_view["wecom_webhook"] = ""
    dt_hook = cfg_view.get("dingtalk_webhook") or ""
    cfg_view["dingtalk_webhook_set"] = bool(dt_hook)
    cfg_view["dingtalk_webhook_hint"] = ("…" + dt_hook[-6:]) if dt_hook else ""
    cfg_view["dingtalk_webhook"] = ""
    cfg_view["dingtalk_secret_set"] = bool(cfg_view.get("dingtalk_secret"))
    cfg_view["dingtalk_secret"] = ""
    for k in ("ntfy_url", "gotify_url"):
        v = cfg_view.get(k) or ""
        cfg_view[k + "_set"] = bool(v)
        cfg_view[k + "_hint"] = ("…" + v[-6:]) if v else ""
        cfg_view[k] = ""
    bk = cfg_view.get("bark_key") or ""
    cfg_view["bark_key_set"] = bool(bk)
    cfg_view["bark_key_hint"] = ("…" + bk[-6:]) if bk else ""
    cfg_view["bark_key"] = ""

    projects = [project_view(p, cfg) for p in q("SELECT * FROM projects ORDER BY id")]
    track = [p for p in projects if p["mode"] != "once"]
    # 概览「最近更新」：直接按 GitHub 的发布时间倒序，最新的版本排最上面
    updates = q(
        "SELECT r.id AS release_id, r.project_id, r.tag, r.name, r.published_at, r.html_url, r.body,"
        " p.name AS project_name, p.repo AS repo, COALESCE(p.mode,'track') AS mode"
        " FROM releases r JOIN projects p ON p.id=r.project_id"
        " ORDER BY COALESCE(r.published_at,0) DESC, r.id DESC LIMIT 100")
    # 带上每个版本已落盘的产物，前端据此提供下载入口（多文件时提示去版本库选）
    _assets_by_release = {}
    for _a in q("SELECT id, release_id, name, size, status, local_path FROM assets"
                " WHERE status='done' ORDER BY release_id, name"):
        _assets_by_release.setdefault(_a["release_id"], []).append(_a)
    for _u in updates:
        _u["assets"] = _assets_by_release.get(_u["release_id"], [])
    total_bytes = q1("SELECT COALESCE(SUM(size),0) AS b FROM assets WHERE status='done'")["b"]
    disk = 0
    try:
        usage = shutil.disk_usage(cfg["download_root"] if os.path.isdir(cfg["download_root"]) else DATA_DIR)
        disk = {"total": usage.total, "free": usage.free, "used": usage.used}
    except Exception:
        disk = {}
    nxt = q1("SELECT value FROM settings WHERE key='next_cleanup_at'")
    nxt_check = q1("SELECT MIN(next_check_at) AS t FROM projects WHERE enabled=1 AND next_check_at>0")
    return {
        "app": {"name": APP_NAME, "version": VERSION, "base": ""},
        # 非局域网访问标记：前端据此决定是否弹警示条（开了 lan_guard 才弹；
        # HTTPS+已设令牌视为无风险，前端会自行不弹）
        "access_env": {"remote": bool(remote), "https": bool(https),
                       "lan_guard": str(cfg_view.get("lan_guard") or "0") == "1"},
        "settings": cfg_view,
        "projects": projects,
        "stats": {
            "projects": len(track),
            "enabled": len([p for p in track if p["enabled"]]),
            "once": len(projects) - len(track),
            "monitor": len([p for p in track if p["mode"] == "monitor"]),
            "releases": q1("SELECT COUNT(*) AS c FROM releases")["c"],
            "assets": q1("SELECT COUNT(*) AS c FROM assets WHERE status='done'")["c"],
            # 有产物落盘的项目数 / 版本数：概览「已下载」卡用
            "projects_with_assets": q1("SELECT COUNT(DISTINCT project_id) AS c FROM assets WHERE status='done'")["c"],
            "releases_with_assets": q1("SELECT COUNT(DISTINCT release_id) AS c FROM assets WHERE status='done'")["c"],
            "bytes": total_bytes,
            "disk": disk,
        },
        "updates": updates,
        "logs": q("SELECT * FROM logs ORDER BY id DESC LIMIT 100"),
        # 日志总量，仅用于设置页展示「现在占了多少」（60 秒缓存，避免轮询扫全表）
        "log_stats": log_stats_cached(),
        "scheduler": {
            "now": now_ts(),
            "next_cleanup": to_int(nxt["value"], 0) if nxt else 0,
            "next_check": to_int(nxt_check["t"], 0) if nxt_check else 0,
            "active": list(_ACTIVE.keys()),
        },
    }


class Handler(BaseHTTPRequestHandler):
    server_version = APP_NAME + "/" + VERSION
    protocol_version = "HTTP/1.1"

    # ---------- 基础 ----------
    def log_message(self, fmt, *args):
        if os.environ.get("APP_HTTP_LOG") == "1":
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def route(self):
        path = urllib.parse.urlsplit(self.path).path
        return path or "/"

    def send_json(self, obj, code=200, extra_headers=None):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def send_error_json(self, code, msg):
        self.send_json({"ok": False, "error": msg}, code)

    def send_bytes(self, body, filename, ctype="application/octet-stream"):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Disposition", 'attachment; filename="%s"' % filename)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        n = to_int(self.headers.get("Content-Length"), 0) or 0
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            return {}

    def authed(self):
        token = (settings().get("access_token") or "").strip()
        if not token:
            return True
        given = self.headers.get("X-Auth-Token") or ""
        if not given:
            cookie = self.headers.get("Cookie") or ""
            m = re.search(r"guf_token=([^;]+)", cookie)
            if m:
                given = urllib.parse.unquote(m.group(1))
        if not given:
            given = (urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("token") or [""])[0]
        return bool(given) and hmac.compare_digest(given, token)

    def dl_ticket_ok(self, path):
        """下载票据通道：票由已登录的前端换取，随取随用，不落任何长期凭据。"""
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        return pop_dl_ticket((q.get("ticket") or [""])[0], path)

    # ---------- GET ----------
    def client_is_lan(self):
        """反代场景下 REMOTE_ADDR 全是代理本机，优先取 X-Forwarded-For / X-Real-IP 首个 IP。
        只用于警示条展示，不参与鉴权——伪造头最坏让攻击者自己看不到提示，无安全影响。"""
        ip = ""
        for h in ("X-Forwarded-For", "X-Real-IP"):
            v = (self.headers.get(h) or "").strip()
            if v:
                ip = v.split(",")[0].strip()
                break
        if not ip:
            try:
                ip = self.client_address[0]
            except Exception:
                ip = ""
        return is_lan_ip(ip)

    def client_is_https(self):
        """应用自己不处理 TLS，靠反代透传的头判断 HTTPS。
        只用于决定警示条是否展示，伪造头最坏让访客自己看不到提示，无安全影响。"""
        v = (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
        if v == "https":
            return True
        return (self.headers.get("X-Forwarded-SSL") or "").strip().lower() == "on"

    def do_GET(self):
        path = self.route()
        if path == "/api/health":
            return self.send_json({"ok": True, "version": VERSION})
        if path.startswith("/api/") and not self.authed() and not self.dl_ticket_ok(path):
            return self.send_error_json(401, "需要访问令牌")

        try:
            if path == "/api/state":
                return self.send_json(state_payload(remote=not self.client_is_lan(),
                                                    https=self.client_is_https()))

            if path == "/api/update/check":
                # 注意：不要把查询参数命名为 q，那会遮蔽模块级的 q() 查询函数
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                force = qs.get("force", [""])[0] in ("1", "true", "yes")
                return self.send_json(update_check(force=force))
            if path == "/api/update/status":
                return self.send_json(update_status())

            if path == "/api/backup/export":
                try:
                    data, name = build_backup_zip()
                except Exception as e:
                    return self.send_error_json(500, "生成备份失败：%s" % e)
                log("导出备份 %s（%s）" % (name, human_size(len(data))), "info")
                return self.send_bytes(data, name, "application/zip")

            if path == "/api/logs":
                qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                limit = min(1000, to_int(qs.get("limit", ["200"])[0], 200))
                after = to_int(qs.get("after", ["0"])[0], 0)
                rows = q("SELECT * FROM logs WHERE id>? ORDER BY id DESC LIMIT ?", (after, limit))
                return self.send_json({"ok": True, "logs": rows})

            if path == "/api/logs/export":
                return self.export_logs()

            if path == "/api/projects":
                cfg = settings()
                return self.send_json({"ok": True, "projects": [project_view(p, cfg) for p in q("SELECT * FROM projects ORDER BY id")]})

            m = re.match(r"^/api/projects/(\d+)/releases$", path)
            if m:
                pid = int(m.group(1))
                qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                # with_body=1 时附带 Release 更新说明（版本日志弹窗用），body 入库时已截断 4000 字
                with_body = qs.get("with_body", ["0"])[0] == "1"
                limit = max(0, min(50, to_int(qs.get("limit", ["0"])[0], 0)))  # 0 = 不限
                cols = ("id, project_id, tag, name, published_at, is_prerelease, html_url, body, fetched_at"
                        if with_body else
                        "id, project_id, tag, name, published_at, is_prerelease, html_url, fetched_at")
                sql = "SELECT %s FROM releases WHERE project_id=? ORDER BY published_at DESC, id DESC" % cols
                if limit:
                    sql += " LIMIT %d" % limit
                rows = q(sql, (pid,))
                for r in rows:
                    r["assets"] = q("SELECT * FROM assets WHERE release_id=? ORDER BY name", (r["id"],))
                    r["downloaded"] = sum(1 for a in r["assets"] if a["status"] == "done")
                return self.send_json({"ok": True, "releases": rows})

            m = re.match(r"^/api/releases$", path)
            if m:
                rows = q("SELECT r.id, r.project_id, r.tag, r.name, r.published_at, r.is_prerelease,"
                         " r.html_url, r.fetched_at, p.name AS project_name"
                         " FROM releases r LEFT JOIN projects p ON p.id=r.project_id"
                         " ORDER BY r.published_at DESC LIMIT 200")
                for r in rows:
                    r["assets"] = q("SELECT * FROM assets WHERE release_id=? ORDER BY name", (r["id"],))
                return self.send_json({"ok": True, "releases": rows})

            if path == "/api/files/tree":
                return self.send_json(build_file_tree())

            m = re.match(r"^/api/files/(\d+)$", path)
            if m:
                return self.serve_file(int(m.group(1)))

            # 静态资源
            rel = path.lstrip("/")
            if rel in ("", "index.html"):
                rel = "index.html"
            full = os.path.abspath(os.path.join(WEB_DIR, rel))
            if not full.startswith(os.path.abspath(WEB_DIR)) or not os.path.isfile(full):
                return self.send_error_json(404, "Not Found")
            ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
                ctype += "; charset=utf-8"
            with open(full, "rb") as fh:
                body = fh.read()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(body)
        except BrokenPipeError:
            pass
        except Exception as e:
            log("HTTP GET %s 失败：%s" % (path, e), "error")
            try:
                self.send_error_json(500, str(e))
            except Exception:
                pass

    def export_logs(self):
        """把程序日志导出成 txt：按时间正序，带级别与项目名，方便存档排查。"""
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        level = (qs.get("level", ["all"])[0] or "all").strip().lower()
        filtered = level in ("info", "warn", "error")
        sql = ("SELECT l.ts, l.level, l.message, p.name AS project_name FROM logs l"
               " LEFT JOIN projects p ON p.id=l.project_id")
        args = ()
        if filtered:
            sql += " WHERE l.level=?"
            args = (level,)
        rows = q(sql + " ORDER BY l.id ASC", args)

        def stamp(ts):
            try:
                return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
            except Exception:
                return "-"

        out = [
            "GhubFreeBox 运行日志",
            "导出时间：" + datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "筛选级别：%s · 共 %d 条 · 按时间正序" % (level if filtered else "全部", len(rows)),
            "-" * 64,
        ]
        for r in rows:
            proj = ("[" + str(r["project_name"]) + "] ") if r.get("project_name") else ""
            msg = str(r.get("message") or "").replace("\r", " ").replace("\n", " ")
            out.append("%s [%-5s] %s%s" % (stamp(r.get("ts")), str(r.get("level") or "info"), proj, msg))
        # BOM 让 Windows 记事本直接按 UTF-8 打开，不乱码
        text = ("\ufeff" + "\n".join(out) + "\n").encode("utf-8")
        name = "ghubfreebox-logs-" + datetime.now().strftime("%Y%m%d-%H%M%S") + ".txt"
        return self.send_bytes(text, name, "text/plain; charset=utf-8")

    def serve_file(self, aid):
        a = q1("SELECT * FROM assets WHERE id=?", (aid,))
        if not a:
            return self.send_error_json(404, "文件不存在或已被清理")
        # 记录路径失效时先按文件名找一下真身并归位，找不到才报 404
        path = ensure_asset_file(a)
        if not path:
            return self.send_error_json(404, "文件不存在或已被清理")
        size = os.path.getsize(path)
        ctype = "application/vnd.android.package-archive" if path.lower().endswith(".apk") else \
            (mimetypes.guess_type(path)[0] or "application/octet-stream")
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        partial = False
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)", rng)
            if m:
                if m.group(1):
                    start = int(m.group(1))
                if m.group(2):
                    end = min(int(m.group(2)), size - 1)
                if not m.group(1) and m.group(2):
                    start = max(0, size - int(m.group(2)))
                partial = True
        if start > end or start >= size:
            self.send_response(416)
            self.send_header("Content-Range", "bytes */%d" % size)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        length = end - start + 1
        self.send_response(206 if partial else 200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        if partial:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        self.send_header("Content-Disposition", 'attachment; filename="%s"' % urllib.parse.quote(a["name"]))
        self.end_headers()
        with open(path, "rb") as fh:
            fh.seek(start)
            left = length
            while left > 0:
                chunk = fh.read(min(256 * 1024, left))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)

    # ---------- POST / PUT / DELETE ----------
    def do_POST(self):
        path = self.route()
        if path == "/api/auth":
            body = self.read_json()
            token = (settings().get("access_token") or "").strip()
            if not token:
                return self.send_json({"ok": True, "session_hours": 0})
            if hmac.compare_digest(str(body.get("token") or ""), token):
                # 登录有效期：>0 时 Cookie 与前端会话都按小时过期，到期重新弹令牌框；0 = 记住这台浏览器
                hours = to_int(settings().get("auth_session_hours"), 0)
                max_age = hours * 3600 if hours > 0 else 2592000
                cookie = "guf_token=%s; Path=/; Max-Age=%d; SameSite=Lax" % (urllib.parse.quote(token), max_age)
                return self.send_json({"ok": True, "session_hours": hours}, 200, {"Set-Cookie": cookie})
            return self.send_error_json(403, "令牌不正确")
        if not self.authed():
            return self.send_error_json(401, "需要访问令牌")

        try:
            # 换取一次性下载票：前端拿它拼临时下载地址，避免把令牌暴露在页面链接里
            if path == "/api/dl_ticket":
                body = self.read_json()
                target = str(body.get("target") or "")
                if not (_DL_TARGET_RE.match(target) or target in _DL_TARGET_FIXED):
                    return self.send_error_json(400, "不支持的下载目标")
                return self.send_json({"ok": True, "ticket": make_dl_ticket(target), "ttl": _DL_TICKET_TTL})
            if path == "/api/projects":
                return self.create_project()
            if path == "/api/once/preview":
                return self.preview_once()
            if path == "/api/once":
                return self.create_once()
            if path == "/api/backup/restore":
                return self.restore_backup()
            if path == "/api/update/apply":
                r = update_apply()
                if r.get("ok"):
                    # execv 原地重启：重启后 apply_overlay() 会切到新覆盖层
                    schedule_restart()
                return self.send_json(r)
            if path == "/api/update/restart":
                schedule_restart()
                return self.send_json({"ok": True, "restart": True})
            m = re.match(r"^/api/projects/(\d+)/check$", path)
            if m:
                pid = int(m.group(1))
                # 不清零 next_check_at：手动检查只是加查一次，完成时若原定计划仍在未来就保留
                # （旧版在这里清零，导致手动检查总是重置轮询节奏）
                dispatch(pid, "manual")
                return self.send_json({"ok": True})
            m = re.match(r"^/api/projects/(\d+)/cleanup$", path)
            if m:
                pid = int(m.group(1))
                p = q1("SELECT * FROM projects WHERE id=?", (pid,))
                if not p:
                    return self.send_error_json(404, "项目不存在")
                if (p.get("mode") or "track").strip() == "monitor":
                    return self.send_json({"ok": True, "removed": 0, "skipped": True})
                cfg = settings()
                qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                keep = project_keep(p, cfg)
                if (qs.get("dry_run") or ["0"])[0] == "1":
                    n, b = estimate_prune(pid, keep, cfg["download_root"])
                    return self.send_json({"ok": True, "dry_run": True, "removed": n, "bytes": b, "keep": keep})
                n = prune_project(pid, keep, only_files_under=cfg["download_root"],
                                  logf=lambda s: log(s, "info", pid))
                return self.send_json({"ok": True, "removed": n})
            if path == "/api/check_all":
                for p in q("SELECT id FROM projects WHERE enabled=1"):
                    dispatch(p["id"], "manual")
                return self.send_json({"ok": True})
            if path == "/api/pause_all":
                # 只暂停长期订阅（track/silent/monitor）；一次性任务是等人来跑的，不动
                n = q1("SELECT COUNT(*) AS c FROM projects WHERE enabled=1 AND COALESCE(mode,'track')!='once'")["c"]
                if n:
                    db().execute("UPDATE projects SET enabled=0, next_check_at=NULL"
                                 " WHERE enabled=1 AND COALESCE(mode,'track')!='once'")
                    db().commit()
                    log("全部暂停：%d 个订阅已停用，已下载文件不受影响，可逐个项目恢复" % n)
                return self.send_json({"ok": True, "paused": n})
            if path == "/api/resume_all":
                # 与全部暂停对称：恢复全部长期订阅；一次性任务本来就该停着，不动。
                # next_check_at 保持 NULL（与单个项目「启用」一致）→ 调度器 10 秒内先各查一次，随后回到各自节奏
                n = q1("SELECT COUNT(*) AS c FROM projects WHERE enabled=0 AND COALESCE(mode,'track')!='once'")["c"]
                if n:
                    db().execute("UPDATE projects SET enabled=1"
                                 " WHERE enabled=0 AND COALESCE(mode,'track')!='once'")
                    db().commit()
                    log("全部恢复：%d 个订阅已启用，10 秒内开始第一轮检查" % n)
                return self.send_json({"ok": True, "resumed": n})
            if path == "/api/bulk":
                # 多选批量操作：一次请求改完，语义与逐个 PUT /projects/<id> 完全一致。
                # 只对长期订阅生效；一次性任务不参与（改运行方式没有意义）。
                body = self.read_json()
                ids = body.get("ids") or []
                act = str(body.get("action") or "").strip()
                actions = {
                    "subscribe": ("track", 1),    # 自动下载 + 推送通知
                    "silent":    ("silent", 1),   # 自动下载，不通知
                    "monitor":   ("monitor", 1),  # 仅推通知，文件不落盘
                    "resume":    (None, 1),       # 保持原运行方式恢复，不改模式
                    "pause":     (None, 0),       # 停用：不下载也不推送，已有文件保留
                }
                if act not in actions:
                    return self.send_error_json(400, "未知的批量操作")
                if not isinstance(ids, list) or not ids:
                    return self.send_error_json(400, "未选择任何项目")
                try:
                    id_list = [int(x) for x in ids]
                except (TypeError, ValueError):
                    return self.send_error_json(400, "项目 id 不合法")
                mode, enabled = actions[act]
                marks = ",".join("?" * len(id_list))
                row = q1("SELECT COUNT(*) AS c FROM projects WHERE id IN (%s)"
                         " AND COALESCE(mode,'track')!='once'" % marks, id_list)
                n = row["c"]
                if n:
                    if act == "pause":
                        # 暂停：与全部暂停一致，next_check_at 置 NULL 表示不参与调度
                        db().execute("UPDATE projects SET enabled=0, next_check_at=NULL"
                                     " WHERE id IN (%s) AND COALESCE(mode,'track')!='once'" % marks, id_list)
                    elif act == "resume":
                        # 保模式恢复：只置启用，不动 mode/ETag；next_check_at 保持 NULL → 调度器 10 秒内先各查一次
                        n = q1("SELECT COUNT(*) AS c FROM projects WHERE id IN (%s)"
                               " AND COALESCE(mode,'track')!='once' AND enabled=0" % marks, id_list)["c"]
                        if n:
                            db().execute("UPDATE projects SET enabled=1 WHERE id IN (%s)"
                                         " AND COALESCE(mode,'track')!='once' AND enabled=0" % marks, id_list)
                    else:
                        # 改运行方式：清 ETag 让新逻辑立即生效，next_check_at 置为现在 → 10 秒内先查一次
                        db().execute("UPDATE projects SET enabled=1, mode=?, etag=NULL, next_check_at=?"
                                     " WHERE id IN (%s) AND COALESCE(mode,'track')!='once'" % marks,
                                     [mode, now_ts()] + id_list)
                    db().commit()
                    if n:
                        log("批量%s：%d 个项目" % ({"subscribe": "订阅", "silent": "静默下载",
                                                   "monitor": "改为仅推送", "resume": "恢复",
                                                   "pause": "暂停"}[act], n))
                return self.send_json({"ok": True, "affected": n})
            if path == "/api/cleanup_all":
                return self.send_json({"ok": True, "removed": cleanup_all(logf=log)})
            if path == "/api/proxy/test":
                return self.test_proxy()
            if path == "/api/mirror/test":
                return self.test_mirror()
            if path == "/api/notify/test":
                return self.test_notify()
            if path == "/api/settings":
                return self.save_settings()
            return self.send_error_json(404, "Not Found")
        except Exception as e:
            log("HTTP POST %s 失败：%s" % (path, traceback.format_exc(limit=2)), "error")
            return self.send_error_json(500, str(e))

    def do_PUT(self):
        path = self.route()
        if not self.authed():
            return self.send_error_json(401, "需要访问令牌")
        m = re.match(r"^/api/projects/(\d+)$", path)
        if not m:
            return self.send_error_json(404, "Not Found")
        pid = int(m.group(1))
        body = self.read_json()
        p = q1("SELECT * FROM projects WHERE id=?", (pid,))
        if not p:
            return self.send_error_json(404, "项目不存在")
        try:
            fields, args = [], []
            if "name" in body:
                fields.append("name=?"); args.append((body.get("name") or p["repo"]).strip()[:80])
            if "repo" in body:
                repo = parse_repo(body.get("repo"))
                if not repo:
                    return self.send_error_json(400, "仓库地址格式不正确")
                fields.append("repo=?"); args.append(repo)
                if repo != p["repo"]:
                    # 换仓库：旧版本记录与文件不再属于当前项目
                    old_root = settings()["download_root"]
                    for a in q("SELECT local_path FROM assets WHERE project_id=?", (pid,)):
                        if a["local_path"] and os.path.isfile(a["local_path"]):
                            try:
                                os.remove(a["local_path"])
                            except OSError:
                                pass
                    for slug in (project_slug(p["repo"], pid),
                                 safe_name(p["repo"].replace("/", "__"))):
                        old_slug = os.path.join(old_root, slug)
                        if os.path.isdir(old_slug) and os.path.abspath(old_slug).startswith(os.path.abspath(old_root)):
                            shutil.rmtree(old_slug, ignore_errors=True)
                    db().execute("DELETE FROM assets WHERE project_id=?", (pid,))
                    db().execute("DELETE FROM releases WHERE project_id=?", (pid,))
                    db().execute("UPDATE projects SET etag=NULL WHERE id=?", (pid,))
                    db().commit()
            for key in ("include_kw", "exclude_kw"):
                if key in body:
                    fields.append("%s=?" % key); args.append((body.get(key) or "").strip())
            if "keep_versions" in body:
                fields.append("keep_versions=?"); args.append(to_int(body.get("keep_versions"), None))
            if "allow_prerelease" in body:
                fields.append("allow_prerelease=?"); args.append(1 if body.get("allow_prerelease") else 0)
            if "proxy" in body:
                fields.append("proxy=?"); args.append((body.get("proxy") or "").strip())
            if "interval_hours" in body:
                iv = body.get("interval_hours")
                fields.append("interval_hours=?"); args.append(float(iv) if iv not in (None, "", 0) else None)
            if "enabled" in body:
                fields.append("enabled=?"); args.append(1 if body.get("enabled") else 0)
            if "mode" in body:
                m = str(body.get("mode") or "").strip()
                if m not in ("track", "silent", "monitor"):
                    return self.send_error_json(400, "运行方式不正确")
                fields.append("mode=?"); args.append(m)
                # 换模式后强制重新拉取一次，别让旧 ETag 挡住新逻辑
                fields.append("etag=NULL")
                fields.append("next_check_at=?"); args.append(now_ts())
            if "reset_timer" in body and body.get("reset_timer"):
                fields.append("next_check_at=?"); args.append(now_ts())
            if not fields:
                return self.send_json({"ok": True})
            args.append(pid)
            db().execute("UPDATE projects SET %s WHERE id=?" % ",".join(fields), args)
            db().commit()
            return self.send_json({"ok": True, "project": project_view(q1("SELECT * FROM projects WHERE id=?", (pid,)))})
        except Exception as e:
            return self.send_error_json(400, str(e))

    def do_DELETE(self):
        path = self.route()
        if not self.authed():
            return self.send_error_json(401, "需要访问令牌")
        if path == "/api/files/path":
            qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            rel = (qs.get("path", [""])[0] or "")
            r = delete_file_tree_path(rel)
            if r.get("error"):
                return self.send_error_json(400, r["error"])
            return self.send_json(r)
        mf = re.match(r"^/api/files/(\d+)$", path)
        if mf:
            r = delete_asset_file(int(mf.group(1)))
            if r.get("error"):
                return self.send_error_json(400, r["error"])
            return self.send_json(r)
        m = re.match(r"^/api/projects/(\d+)$", path)
        if not m:
            return self.send_error_json(404, "Not Found")
        pid = int(m.group(1))
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        purge = (qs.get("purge", ["1"])[0] != "0")
        p = q1("SELECT * FROM projects WHERE id=?", (pid,))
        if not p:
            return self.send_error_json(404, "项目不存在")
        if purge:
            cfg = settings()
            for a in q("SELECT local_path FROM assets WHERE project_id=?", (pid,)):
                if a["local_path"] and os.path.isfile(a["local_path"]):
                    try:
                        os.remove(a["local_path"])
                    except OSError:
                        pass
            for slug in (project_slug(p["repo"], pid),
                         safe_name(p["repo"].replace("/", "__"))):
                slug_dir = os.path.join(cfg["download_root"], slug)
                if os.path.isdir(slug_dir) and os.path.abspath(slug_dir).startswith(os.path.abspath(cfg["download_root"])):
                    shutil.rmtree(slug_dir, ignore_errors=True)
        db().execute("DELETE FROM assets WHERE project_id=?", (pid,))
        db().execute("DELETE FROM releases WHERE project_id=?", (pid,))
        db().execute("DELETE FROM runs WHERE project_id=?", (pid,))
        db().execute("DELETE FROM projects WHERE id=?", (pid,))
        db().commit()
        log("已删除项目 %s%s" % (p["name"], "（含文件）" if purge else ""))
        return self.send_json({"ok": True})

    # ---------- 业务 ----------
    def create_project(self):
        body = self.read_json()
        repo = parse_repo(body.get("repo"))
        if not repo:
            return self.send_error_json(400, "请填写 owner/repo 或 GitHub 仓库链接")
        if q1("SELECT id FROM projects WHERE repo=?", (repo,)):
            return self.send_error_json(400, "该项目已在跟踪列表中")
        include = (body.get("include_kw") if body.get("include_kw") is not None else ".apk").strip()
        exclude = (body.get("exclude_kw") if body.get("exclude_kw") is not None else ".sig,.asc,.sha256,.md5").strip()
        name = (body.get("name") or repo.split("/")[-1]).strip()[:80]
        keep = to_int(body.get("keep_versions"), None)
        iv = body.get("interval_hours")
        mode = str(body.get("mode") or "track").strip()
        mode = mode if mode in ("track", "silent", "monitor") else "track"
        pid = x(
            "INSERT INTO projects(name, repo, include_kw, exclude_kw, keep_versions, allow_prerelease,"
            " proxy, interval_hours, enabled, next_check_at, created_at, mode) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (name, repo, include, exclude, keep, 1 if body.get("allow_prerelease") else 0,
             (body.get("proxy") or "").strip(), float(iv) if iv not in (None, "", 0) else None,
             1 if body.get("enabled", True) else 0, now_ts(), now_ts(), mode),
        )
        log("新建项目 %s → %s（%s）" % (name, repo,
            {"monitor": "仅推通知", "silent": "静默下载不通知"}.get(mode, "订阅并下载")), "info", pid)
        cfg_chk = settings()
        if mode == "monitor" and not any(channel_enabled(cfg_chk, ch) for ch in NOTIFY_CHANNELS):
            log("仅推通知项目尚未配置任何通知渠道，新版本只会记录在面板里", "warn", pid)
        dispatch(pid, "create")
        return self.send_json({"ok": True, "id": pid})

    def preview_once(self):
        """一次性下载的第一步：拿几个版本的产物清单，先让人挑，别一上来就下几百 MB。"""
        body = self.read_json()
        repo = parse_repo(body.get("repo"))
        if not repo:
            return self.send_error_json(400, "请填写 owner/repo 或 GitHub 仓库链接")
        cfg = settings()
        proxy = effective_proxy({"proxy": (body.get("proxy") or "").strip()}, cfg)
        url = "https://api.github.com/repos/%s/releases?per_page=6" % repo
        try:
            st, payload, _ = api_fetch(url, gh_headers(cfg.get("github_token")), proxy, cfg=cfg, timeout=25)
        except Exception as e:
            return self.send_error_json(502, "拉取 Release 失败：%s" % e)
        if st == 404:
            return self.send_error_json(404, "仓库不存在，或者还没发布过 Release")
        if st == 403:
            return self.send_error_json(403, "GitHub 接口限流了，去设置里填个 Token 再试")
        if not isinstance(payload, list) or not payload:
            return self.send_error_json(404, "这个仓库还没有 Release")

        skip = (".sig", ".asc", ".sha256", ".sha512", ".md5", ".pem", ".txt")
        releases = []
        for rel in payload:
            if rel.get("draft") or rel.get("prerelease"):
                continue
            assets = []
            for a in rel.get("assets") or []:
                n = (a.get("name") or "").strip()
                if not n or n.lower().endswith(skip):
                    continue
                assets.append({
                    "name": n,
                    "size": a.get("size") or 0,
                    "exists": bool(q1("SELECT id FROM assets WHERE name=? AND status='done' LIMIT 1", (n,))),
                })
            if not assets:
                continue
            releases.append({
                "tag": rel.get("tag_name"),
                "published_at": iso_epoch(rel.get("published_at") or rel.get("created_at")),
                "html_url": rel.get("html_url"),
                "assets": assets,
            })
        if not releases:
            return self.send_error_json(404, "这个仓库的 Release 里没有可下载的产物")
        return self.send_json({"ok": True, "repo": repo, "name": repo.split("/")[-1],
                               "releases": releases})

    def create_once(self):
        body = self.read_json()
        repo = parse_repo(body.get("repo"))
        if not repo:
            return self.send_error_json(400, "请填写 owner/repo 或 GitHub 仓库链接")
        files = body.get("files") if isinstance(body.get("files"), list) else []
        files = [str(f).strip() for f in files if str(f).strip()][:30]
        if not files:
            return self.send_error_json(400, "至少选一个文件")
        tag = (body.get("tag") or "").strip()
        name = (body.get("name") or repo.split("/")[-1]).strip()[:80]
        payload = json.dumps({"tag": tag, "files": files}, ensure_ascii=False)
        pid = x(
            "INSERT INTO projects(name, repo, include_kw, exclude_kw, keep_versions, allow_prerelease,"
            " proxy, interval_hours, enabled, next_check_at, created_at, mode, once_files)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (name, repo, "", "", None, 1 if body.get("allow_prerelease") else 0,
             (body.get("proxy") or "").strip(), None, 1, now_ts(), now_ts(), "once", payload),
        )
        log("一次性下载 %s（%s，%d 个文件）" % (repo, tag or "最新版", len(files)), "info", pid)
        dispatch(pid, "once")
        return self.send_json({"ok": True, "id": pid})

    def restore_backup(self):
        """接收 zip 原始字节（前端以 application/zip 直传），校验后替换库并重启。"""
        n = to_int(self.headers.get("Content-Length"), 0) or 0
        if n <= 0:
            return self.send_error_json(400, "没有收到备份文件")
        if n > BACKUP_MAX:
            return self.send_error_json(413, "备份文件超过 64 MB，请确认选对了文件")
        raw = self.rfile.read(n)
        try:
            keep = restore_from_zip(raw)
        except Exception as e:
            return self.send_error_json(400, "恢复失败：%s" % e)
        log("已从备份恢复数据库，原库保存为 %s，准备重启" % keep, "warn")
        self.send_json({"ok": True, "restart": True, "backup": keep})
        schedule_restart()

    def save_settings(self):
        body = self.read_json()
        patch = {}
        for k in ("global_proxy", "poll_interval_hours", "cleanup_interval_hours", "keep_versions",
                  "max_concurrent"):
            if k in body:
                patch[k] = str(body[k]).strip() if body[k] is not None else ""
        if "storage_layout" in body:
            v = str(body.get("storage_layout") or "").strip()
            if v not in LAYOUTS:
                return self.send_error_json(400, "存放方式不合法")
            patch["storage_layout"] = v
        for k in ("public_base_url", "mirror_prefixes",
                  "notify_title_template", "notify_body_template"):
            if k in body:
                patch[k] = str(body[k] or "").strip()
        if "fetch_channel" in body:
            v = str(body.get("fetch_channel") or "").strip().lower()
            if v not in CHANNELS:
                return self.send_error_json(400, "下载通道不合法")
            if v == "proxy" and not (body.get("global_proxy") or "").strip() \
                    and not (settings().get("global_proxy") or "").strip():
                return self.send_error_json(400, "选了代理通道，但还没填代理地址")
            patch["fetch_channel"] = v
        for k in ("log_max_mb", "log_max_days"):
            if k in body:
                try:
                    n = int(float(str(body[k]).strip() or 0))
                except (TypeError, ValueError):
                    return self.send_error_json(400, "日志留存请填数字（0 表示不限）")
                if n < 0 or n > 1000000:
                    return self.send_error_json(400, "日志留存数值超出范围")
                patch[k] = str(n)
        if "mirror_mode" in body:
            v = str(body.get("mirror_mode") or "").strip().lower()
            if v not in MIRROR_MODES:
                return self.send_error_json(400, "加速模式不合法")
            patch["mirror_mode"] = v
        if len(patch.get("notify_title_template", "")) > 120:
            return self.send_error_json(400, "通知标题模板太长了（120 字以内）")
        if len(patch.get("notify_body_template", "")) > 20000:
            return self.send_error_json(400, "通知正文模板太长了（20000 字以内）")
        if body.get("feishu_webhook"):
            hook = str(body["feishu_webhook"]).strip()
            if not hook.startswith("http"):
                return self.send_error_json(400, "Webhook 必须是 http(s) 地址")
            patch["feishu_webhook"] = hook
        if "clear_feishu_webhook" in body and body["clear_feishu_webhook"]:
            patch["feishu_webhook"] = ""
        if body.get("feishu_secret"):
            patch["feishu_secret"] = str(body["feishu_secret"]).strip()
        if "clear_feishu_secret" in body and body["clear_feishu_secret"]:
            patch["feishu_secret"] = ""
        # ---- 渠道开关（统一下拉卡：每家各一个布尔）----
        for k in ("ch_feishu_enabled", "ch_dingtalk_enabled", "ch_wecom_enabled",
                  "ch_ntfy_enabled", "ch_gotify_enabled", "ch_bark_enabled"):
            if k in body:
                patch[k] = "1" if str(body[k]) in ("1", "true", "on") else "0"
        # ---- 钉钉 ----
        if body.get("dingtalk_webhook"):
            dt = str(body["dingtalk_webhook"]).strip()
            if not dt.startswith("http"):
                return self.send_error_json(400, "钉钉 Webhook 必须是 http(s) 地址")
            patch["dingtalk_webhook"] = dt
        if body.get("clear_dingtalk_webhook"):
            patch["dingtalk_webhook"] = ""
        if body.get("dingtalk_secret"):
            patch["dingtalk_secret"] = str(body["dingtalk_secret"]).strip()
        if body.get("clear_dingtalk_secret"):
            patch["dingtalk_secret"] = ""
        # ---- 企业微信 ----
        if body.get("wecom_webhook"):
            wc = str(body["wecom_webhook"]).strip()
            if not wc.startswith("http"):
                return self.send_error_json(400, "企业微信 Webhook 必须是 http(s) 地址")
            patch["wecom_webhook"] = wc
        if body.get("clear_wecom_webhook"):
            patch["wecom_webhook"] = ""
        # ---- ntfy / Gotify：地址即配置，极简 ----
        for k in ("ntfy_url", "gotify_url"):
            if body.get(k):
                v = str(body[k]).strip()
                if not v.startswith("http"):
                    return self.send_error_json(400, "%s 地址必须是 http(s)" % k)
                patch[k] = v
            if body.get("clear_" + k):
                patch[k] = ""
        # ---- Bark ----
        if body.get("bark_server") is not None:
            patch["bark_server"] = str(body["bark_server"]).strip() or "https://api.day.app"
        if body.get("bark_key"):
            patch["bark_key"] = str(body["bark_key"]).strip()
        if body.get("clear_bark_key"):
            patch["bark_key"] = ""
        if body.get("github_token"):
            patch["github_token"] = str(body["github_token"]).strip()
        if "clear_github_token" in body and body["clear_github_token"]:
            patch["github_token"] = ""
        if body.get("access_token"):
            patch["access_token"] = str(body["access_token"]).strip()
        if "clear_access_token" in body and body["clear_access_token"]:
            patch["access_token"] = ""
        if "lan_guard" in body:
            patch["lan_guard"] = "1" if str(body["lan_guard"]) in ("1", "true", "on") else "0"
        if "auth_session_hours" in body:
            try:
                n = int(float(str(body["auth_session_hours"]).strip() or 0))
            except (TypeError, ValueError):
                return self.send_error_json(400, "登录有效期请填数字")
            if n < 0 or n > 87600:
                return self.send_error_json(400, "登录有效期超出范围（0-87600 小时）")
            patch["auth_session_hours"] = str(n)
        if patch.get("global_proxy"):
            try:
                split_proxy(patch["global_proxy"])
            except ProxyError as e:
                return self.send_error_json(400, str(e))
        old_root = settings()["download_root"]
        if body.get("download_root_reset"):
            # 显式「恢复默认目录」：清掉手动标记，回落到应用数据目录的 downloads
            patch["download_root"] = ""
            patch["download_root_manual"] = "0"
        elif "download_root" in body:
            v = str(body.get("download_root") or "").strip()
            # 留空＝不修改（与传输助手的存储目录一致），只有填了新路径才切换搬移
            if v:
                if not os.path.isabs(v):
                    return self.send_error_json(400, "下载目录请填绝对路径")
                v = os.path.normpath(v)
                try:
                    os.makedirs(v, exist_ok=True)
                    if not os.path.isdir(v) or not os.access(v, os.W_OK):
                        return self.send_error_json(400, "目录不可写，请先授予 ghubfreebox 访问权限")
                except OSError as e:
                    return self.send_error_json(400, "无法创建或使用目录：%s" % e)
                patch["download_root"] = v
                patch["download_root_manual"] = "1"
        old_layout = storage_layout()
        set_settings(patch)
        moved = 0
        new_root = settings()["download_root"]
        if "download_root" in patch and os.path.abspath(new_root) != os.path.abspath(old_root):
            try:
                moved = move_download_root(old_root, new_root, log)
                log("下载目录改为 %s，已搬移 %d 个文件" % (new_root, moved))
            except Exception as e:
                log("搬移下载目录失败：%s" % e, "error")
        # 存放方式用脏标记控制：值真变了才整理。先置 1 再动文件，整理成功清 0；
        # 中途崩溃标记停在 1，下次启动或下次保存时会自动补完。值没变就不碰文件。
        if patch.get("storage_layout"):
            if patch["storage_layout"] != old_layout:
                _set_layout_flag("1")
                try:
                    moved = relayout_files(log)
                    _set_layout_flag("0")
                    log("存放方式改为「%s」，已整理 %d 个文件" % (
                        "全部平铺" if patch["storage_layout"] == "flat" else "按项目分目录", moved))
                except Exception as e:
                    log("整理已有文件失败：%s" % e, "error")
            elif _layout_flag() == "1":
                # 布局没变但上次欠着一次整理，顺手补掉
                try:
                    moved = relayout_files(log) or moved
                    _set_layout_flag("0")
                    log("补完上次未完成的整理：%d 个文件" % moved)
                except Exception as e:
                    log("整理已有文件失败：%s" % e, "error")
        log("设置已更新：%s" % "、".join(patch.keys()))
        if "log_max_mb" in patch or "log_max_days" in patch:
            cut = trim_logs(force=True)
            if cut:
                log("按新的日志留存策略清理了 %d 条旧日志" % cut)
        return self.send_json({"ok": True, "moved": moved})

    def test_notify(self):
        body = self.read_json()
        cfg = dict(settings())
        # 草稿值覆盖：用户填了还没保存也能测（密码框留空 = 用已存值）
        for k in ("feishu_webhook", "feishu_secret", "dingtalk_webhook", "dingtalk_secret",
                  "wecom_webhook", "ntfy_url", "gotify_url", "bark_server", "bark_key"):
            if body.get(k):
                cfg[k] = str(body[k]).strip()
            if body.get("clear_" + k):
                cfg[k] = ""
        ch = str(body.get("channel") or "feishu").strip().lower()
        if ch not in NOTIFY_CHANNELS:
            return self.send_error_json(400, "未知的通知渠道")
        base = (body.get("public_base_url") or cfg.get("public_base_url") or "").strip().rstrip("/")
        t0 = time.time()
        lines = [
            "**这是一条来自 %s 的测试消息**：收到即说明该渠道配置正确。" % APP_NAME,
            "**时间**：%s" % datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "**版本**：%s v%s" % (APP_NAME, VERSION),
        ]
        buttons = [("打开控制台", base, "default")] if base else None
        ok, err = send_channel(cfg, ch, APP_NAME + " 通知测试", lines, buttons, "turquoise")
        return self.send_json({"ok": ok, "error": err, "channel": ch,
                               "ms": int((time.time() - t0) * 1000)})

    def test_proxy(self):
        body = self.read_json()
        proxy = (body.get("proxy") or settings().get("global_proxy") or "").strip()
        t0 = time.time()
        try:
            st, payload, _ = fetch_json("https://api.github.com/rate_limit",
                                        gh_headers(settings().get("github_token")), proxy, timeout=15)
            core = ((payload or {}).get("resources") or {}).get("core") or {}
            return self.send_json({
                "ok": True,
                "ms": int((time.time() - t0) * 1000),
                "remaining": core.get("remaining"),
                "limit": core.get("limit"),
            })
        except Exception as e:
            return self.send_json({"ok": False, "error": str(e)})

    def test_mirror(self):
        """探测加速前缀：拿一个真实的小 release 资源发 Range 请求，量一下首字节耗时。"""
        body = self.read_json()
        prefix = str(body.get("prefix") or "").strip()
        cfg = settings()
        targets = [r["url"] for r in q(
            "SELECT url FROM assets WHERE status='done' AND url IS NOT NULL ORDER BY id DESC LIMIT 1")]
        target = targets[0] if targets else "https://github.com/octocat/Hello-World/archive/refs/heads/master.zip"
        if prefix and not prefix.lower().startswith("http"):
            return self.send_json({"ok": False, "error": "前缀要以 http(s):// 开头"})
        url = mirror_url(prefix, target) if prefix else target
        t0 = time.time()
        try:
            headers = gh_headers(cfg.get("github_token"), {"Accept": "*/*", "Range": "bytes=0-0"})
            resp = http_open(url, headers, None, timeout=20)
            resp.read(1)
            return self.send_json({"ok": True, "ms": int((time.time() - t0) * 1000),
                                   "code": getattr(resp, "status", 200),
                                   "url": url})
        except Exception as e:
            return self.send_json({"ok": False, "error": str(e), "ms": int((time.time() - t0) * 1000)})


class ConnLimitMixin:
    """同时处理的连接数封顶。

    ThreadingHTTPServer 默认来一个连接开一个线程，而每个线程都会各持一个
    sqlite 连接（线程局部），连接一多内存就跟着涨。这里用信号量兜住，
    超出部分排队等，不会拒绝也不会无限开线程。
    """
    daemon_threads = True
    request_queue_size = 64
    _slots = None

    def server_activate(self):
        super().server_activate()
        self._slots = threading.BoundedSemaphore(MAX_CONN)

    def process_request(self, request, client_address):
        if self._slots is not None:
            self._slots.acquire()
        try:
            super().process_request(request, client_address)
        except Exception:
            if self._slots is not None:
                self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            if self._slots is not None:
                self._slots.release()


class ConnLimitHTTPServer(ConnLimitMixin, ThreadingHTTPServer):
    pass


class UnixHTTPServer(ConnLimitMixin, ThreadingHTTPServer):
    address_family = socket.AF_UNIX

    def server_bind(self):
        try:
            os.unlink(self.server_address)
        except OSError:
            pass
        self.socket.bind(self.server_address)
        try:
            os.chmod(self.server_address, 0o666)
        except OSError:
            pass
        self.server_name = "localhost"
        self.server_port = 0


def _warn_if_ghost_download_root(root):
    """下载目录不在任何挂载点下 = 写的是容器内部空间，重建容器即丢。
    仅在显式注入 APP_DOWNLOAD_ROOT 时提示（Docker 场景）；fnOS 由向导注入
    的路径都在真实卷上（/volN 是挂载点），不会误报。"""
    if not (os.environ.get("APP_DOWNLOAD_ROOT") or "").strip():
        return
    if not root or not os.path.isdir(root):
        return
    try:
        with open("/proc/self/mounts") as f:
            for line in f:
                parts = line.split()
                if len(parts) < 3:
                    continue
                dev, mp, fstype = parts[0], parts[1], parts[2]
                # overlay = 容器可写层；root 与伪文件系统不算"真实挂载"
                if fstype == "overlay" or mp == "/" or mp.startswith(("/proc", "/sys", "/dev", "/run")):
                    continue
                mp = mp.replace("\\040", " ")
                if root == mp or root.startswith(mp.rstrip("/") + "/"):
                    return
    except OSError:
        return
    log("⚠️ 下载目录 %s 不在任何挂载点下：文件会写进容器内部，重建/升级容器后全部丢失！"
        "请为该路径挂载宿主机目录，或将 APP_DOWNLOAD_ROOT 指向已挂载的路径" % root, "warn")


def main():
    ap = argparse.ArgumentParser(description=APP_NAME)
    ap.add_argument("--port", type=int, default=int(os.environ.get("APP_PORT", "28899")))
    ap.add_argument("--host", default=os.environ.get("APP_HOST", "0.0.0.0"))
    ap.add_argument("--data", default=None, help="数据目录")
    ap.add_argument("--unix", default=os.environ.get("APP_UNIX"), help="额外监听 Unix Socket")
    args = ap.parse_args()

    global DATA_DIR, DB_PATH
    if args.data:
        DATA_DIR = os.path.abspath(args.data)
        DB_PATH = os.path.join(DATA_DIR, "app.db")
    os.makedirs(DATA_DIR, exist_ok=True)

    # 在线升级覆盖层：若已装代码包比程序目录新，原地切过去（PID 不变）
    apply_overlay()

    init_db()
    init_pool()
    # 只创建真正的下载目录，不再在数据目录里硬塞一个 downloads/
    try:
        os.makedirs(settings()["download_root"], exist_ok=True)
    except OSError as e:
        log("下载目录不可用：%s" % e, "error")
    # 防呆：下载根没挂载出来时打警告，避免"下载成功但宿主机找不到"的幽灵文件
    try:
        _warn_if_ghost_download_root(settings()["download_root"])
    except Exception:
        pass
    # 启动整理只在必要时做（layout_dirty 标记，替代老版"每次启动都全量扫一遍"）：
    #   无标记 → 首次运行或从老版本升级，全量归位一次后写 0
    #   "1"    → 上次整理中途断了（保存设置时先置 1、成功后清 0），这次补完
    #   "0"    → 存放方式没变过、结构就是对的，直接跳过，启动零开销
    try:
        _root = settings()["download_root"]
        if _root and os.path.isdir(_root) and _layout_flag() != "0":
            _n = relayout_files()
            _set_layout_flag("0")
            if _n:
                log("启动整理：%d 个文件已按当前存放方式归位" % _n)
    except Exception as e:
        log("启动整理失败：%s" % e, "warn")
    db().execute("UPDATE runs SET status='error', message='进程重启，任务中断', finished_at=? WHERE status='running'",
                 (now_ts(),))
    db().commit()
    global NEXT_CLEANUP, NEXT_ROUND_EVAL
    row = q1("SELECT value FROM settings WHERE key='next_cleanup_at'")
    NEXT_CLEANUP = to_int(row["value"], 0) if row else 0
    # 网络健康评估计时器：新装/升级后从下一个轮询周期才开始，不因重启就发通知
    row = q1("SELECT value FROM settings WHERE key='next_round_eval_at'")
    if row and to_int(row["value"], 0) > 0:
        NEXT_ROUND_EVAL = to_int(row["value"], 0)
    else:
        try:
            _rh = max(0.05, float(settings().get("poll_interval_hours") or 6))
        except (TypeError, ValueError):
            _rh = 6.0
        NEXT_ROUND_EVAL = now_ts() + int(_rh * 3600)
        db().execute("INSERT INTO settings(key, value) VALUES('next_round_eval_at', ?)"
                     " ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(NEXT_ROUND_EVAL),))
        db().commit()

    threading.Thread(target=scheduler_loop, name="scheduler", daemon=True).start()

    if args.unix:
        try:
            us = UnixHTTPServer(args.unix, Handler)
            threading.Thread(target=us.serve_forever, name="unix-http", daemon=True).start()
            log("Unix Socket 监听：%s" % args.unix)
        except Exception as e:
            log("Unix Socket 启动失败：%s" % e, "error")

    srv = None
    try:
        srv = ConnLimitHTTPServer((args.host, args.port), Handler)
        srv.daemon_threads = True
    except OSError as e:
        # fnOS 网关模式下端口冲突不应导致整个应用不可用
        log("TCP 端口 %d 不可用：%s（改为仅 Unix Socket 提供服务）" % (args.port, e), "error")
        if not args.unix:
            sys.exit(1)

    host = "127.0.0.1" if args.host in ("0.0.0.0", "::") else args.host
    log("%s v%s 已启动 → %s（数据目录 %s）" % (
        APP_NAME, VERSION,
        ("http://%s:%d" % (host, args.port)) if srv else "unix://" + str(args.unix),
        DATA_DIR))
    if srv is None:
        while not _STOP.is_set():
            time.sleep(1)
        return
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        _STOP.set()
        srv.server_close()


if __name__ == "__main__":
    main()
