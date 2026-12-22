# -*- coding: utf-8 -*-
"""판매관리 DB(SQLite) 연결 · 스키마 · 자동 백업.

- journal_mode 는 DELETE 다. WAL 은 쓰지 않는다: 이 앱의 복구는 ZIP 을 프로그램 폴더에 덮어쓰는 방식이라, 남아 있던
  -wal 파일이 복구한 DB 와 섞이면 깨진다.
- 스키마를 바꿀 때는 이미 있는 MIGRATIONS 항목을 고치지 말고 뒤에 하나를 더한다(PRAGMA user_version). 적용 직전에 백업한다.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterator

from app.data_paths import SALES_BACKUP_DIR, SALES_DB_FILE

BACKUP_KEEP = 30
_init_lock = threading.Lock()
_ready_day = ""

MIGRATIONS: list[str] = [
    # 1단계: 돈
    """
    CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE partner_ext (
        customer_id TEXT PRIMARY KEY, name TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'both', biz_no TEXT NOT NULL DEFAULT '',
        opening_ar INTEGER NOT NULL DEFAULT 0, opening_ap INTEGER NOT NULL DEFAULT 0, memo TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL);
    CREATE TABLE accounts (
        id INTEGER PRIMARY KEY, name TEXT NOT NULL, type TEXT NOT NULL CHECK (type IN ('bank','cash','card')),
        opening_balance INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1, memo TEXT NOT NULL DEFAULT '');
    CREATE TABLE sales (
        id INTEGER PRIMARY KEY, doc_no TEXT NOT NULL UNIQUE, kind TEXT NOT NULL CHECK (kind IN ('sale','return')),
        orig_sale_id INTEGER REFERENCES sales(id), sale_date TEXT NOT NULL, due_date TEXT NOT NULL DEFAULT '',
        customer_id TEXT NOT NULL, customer_name TEXT NOT NULL,
        statement_id TEXT, statement_no TEXT NOT NULL DEFAULT '', statement_customer TEXT NOT NULL DEFAULT '', task_report_id TEXT NOT NULL DEFAULT '', fingerprint TEXT NOT NULL DEFAULT '',
        title TEXT NOT NULL DEFAULT '', total INTEGER NOT NULL, cost INTEGER, cost_no_vat INTEGER NOT NULL DEFAULT 0,
        goods_back INTEGER NOT NULL DEFAULT 1, status TEXT NOT NULL DEFAULT 'confirmed' CHECK (status IN ('confirmed','cancelled')),
        memo TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, cancelled_at TEXT NOT NULL DEFAULT '');
    CREATE UNIQUE INDEX uq_sales_statement ON sales(statement_id) WHERE status = 'confirmed' AND kind = 'sale';
    CREATE INDEX ix_sales_date ON sales(sale_date);
    CREATE INDEX ix_sales_cust ON sales(customer_id);
    CREATE TABLE sale_items (
        id INTEGER PRIMARY KEY, sale_id INTEGER NOT NULL REFERENCES sales(id) ON DELETE CASCADE,
        category TEXT NOT NULL, name TEXT NOT NULL, qty INTEGER NOT NULL, unit_price INTEGER NOT NULL);
    CREATE TABLE purchases (
        id INTEGER PRIMARY KEY, doc_no TEXT NOT NULL UNIQUE, purchase_date TEXT NOT NULL, due_date TEXT NOT NULL DEFAULT '',
        customer_id TEXT NOT NULL, customer_name TEXT NOT NULL, title TEXT NOT NULL DEFAULT '', total INTEGER NOT NULL,
        no_vat INTEGER NOT NULL DEFAULT 0, sale_id INTEGER REFERENCES sales(id),
        status TEXT NOT NULL DEFAULT 'confirmed' CHECK (status IN ('confirmed','cancelled')),
        memo TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, cancelled_at TEXT NOT NULL DEFAULT '');
    CREATE INDEX ix_purchases_date ON purchases(purchase_date);
    CREATE INDEX ix_purchases_sale ON purchases(sale_id);
    CREATE TABLE purchase_items (
        id INTEGER PRIMARY KEY, purchase_id INTEGER NOT NULL REFERENCES purchases(id) ON DELETE CASCADE,
        category TEXT NOT NULL, name TEXT NOT NULL, qty INTEGER NOT NULL, unit_price INTEGER NOT NULL);
    CREATE TABLE cash_tx (
        id INTEGER PRIMARY KEY, tx_date TEXT NOT NULL,
        type TEXT NOT NULL CHECK (type IN ('receipt','payment','refund_out','refund_in','expense','transfer','offset','other_in','other_out')),
        account_id INTEGER REFERENCES accounts(id), to_account_id INTEGER REFERENCES accounts(id),
        customer_id TEXT NOT NULL DEFAULT '', customer_name TEXT NOT NULL DEFAULT '', category TEXT NOT NULL DEFAULT '',
        amount INTEGER NOT NULL CHECK (amount > 0), memo TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'confirmed' CHECK (status IN ('confirmed','cancelled')),
        created_at TEXT NOT NULL, cancelled_at TEXT NOT NULL DEFAULT '');
    CREATE INDEX ix_cash_date ON cash_tx(tx_date);
    CREATE TABLE allocations (
        id INTEGER PRIMARY KEY, cash_id INTEGER NOT NULL REFERENCES cash_tx(id),
        target TEXT NOT NULL CHECK (target IN ('sale','purchase','ar_open','ap_open')), target_id INTEGER,
        amount INTEGER NOT NULL CHECK (amount > 0));
    CREATE INDEX ix_alloc_cash ON allocations(cash_id);
    CREATE INDEX ix_alloc_target ON allocations(target, target_id);
    CREATE TABLE closings (ym TEXT PRIMARY KEY, closed_at TEXT NOT NULL);
    CREATE TABLE audit_log (id INTEGER PRIMARY KEY, at TEXT NOT NULL, action TEXT NOT NULL, ref_type TEXT NOT NULL, ref_id TEXT NOT NULL,
        detail TEXT NOT NULL DEFAULT '');
    CREATE INDEX ix_audit_ref ON audit_log(ref_type, ref_id);
    """,
    # 2단계: 보증 · AS
    """
    CREATE TABLE assets (
        id INTEGER PRIMARY KEY, asset_code TEXT NOT NULL UNIQUE, customer_id TEXT NOT NULL, customer_name TEXT NOT NULL,
        sale_id INTEGER REFERENCES sales(id), name TEXT NOT NULL, serial_no TEXT NOT NULL DEFAULT '', location TEXT NOT NULL DEFAULT '',
        delivered_date TEXT NOT NULL, warranty_months INTEGER NOT NULL, warranty_end TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','retired','cancelled')),
        memo TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
    CREATE INDEX ix_assets_cust ON assets(customer_id);
    CREATE INDEX ix_assets_end ON assets(warranty_end);
    CREATE TABLE asset_components (
        id INTEGER PRIMARY KEY, asset_id INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
        category TEXT NOT NULL, name TEXT NOT NULL, qty INTEGER NOT NULL DEFAULT 1, serial_no TEXT NOT NULL DEFAULT '');
    CREATE TABLE as_tickets (
        id INTEGER PRIMARY KEY, ticket_no TEXT NOT NULL UNIQUE, customer_id TEXT NOT NULL, customer_name TEXT NOT NULL,
        contact TEXT NOT NULL DEFAULT '', asset_id INTEGER REFERENCES assets(id), device_text TEXT NOT NULL DEFAULT '',
        receipt_date TEXT NOT NULL, visit_type TEXT NOT NULL DEFAULT 'shop', symptom TEXT NOT NULL, action_taken TEXT NOT NULL DEFAULT '',
        technician TEXT NOT NULL DEFAULT '', is_free INTEGER NOT NULL DEFAULT 0, free_reason TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'received', task_report_id TEXT NOT NULL DEFAULT '',
        rma_status TEXT NOT NULL DEFAULT 'none', rma_item TEXT NOT NULL DEFAULT '', rma_no TEXT NOT NULL DEFAULT '',
        completed_date TEXT NOT NULL DEFAULT '', memo TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
    CREATE INDEX ix_tickets_cust ON as_tickets(customer_id);
    CREATE INDEX ix_tickets_asset ON as_tickets(asset_id);
    """,
]


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _open() -> sqlite3.Connection:
    SALES_DB_FILE.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(SALES_DB_FILE, timeout=8, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 8000")
    return conn


def snapshot(target: Path) -> None:
    """쓰는 중이어도 깨지지 않는 사본. 파일을 그냥 복사하지 말고 이것을 쓴다(전체 백업도 사용)."""
    part = target.with_name(target.name + ".part")
    src, dst = _open(), sqlite3.connect(part)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    part.replace(target)


def _backup(name: str) -> None:
    SALES_BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    snapshot(SALES_BACKUP_DIR / name)
    daily = sorted(SALES_BACKUP_DIR.glob("sales_[0-9]*.db"))
    for old in daily[:-BACKUP_KEEP]:
        old.unlink(missing_ok=True)


def ensure_ready() -> None:
    """스키마를 최신으로 맞추고, 하루에 한 번 자동 백업한다."""
    global _ready_day
    today = date.today().strftime("%Y%m%d")
    if _ready_day == today and SALES_DB_FILE.exists():
        return
    with _init_lock:
        conn = _open()
        try:
            ver = conn.execute("PRAGMA user_version").fetchone()[0]
            if ver > len(MIGRATIONS):
                raise RuntimeError("판매관리 자료가 이 프로그램보다 새 버전입니다. 업데이트 후 다시 여세요.")
            if ver:
                if ver < len(MIGRATIONS):
                    _backup(f"before_v{len(MIGRATIONS)}_{datetime.now():%Y%m%d_%H%M%S}.db")
                if not (SALES_BACKUP_DIR / f"sales_{today}.db").exists():
                    _backup(f"sales_{today}.db")
            for no in range(ver, len(MIGRATIONS)):
                # executescript 는 앞의 트랜잭션을 끝내므로 BEGIN 부터 COMMIT 까지 한 덩어리로 준다(중간에 실패하면 통째로 취소)
                try:
                    conn.executescript(f"BEGIN IMMEDIATE;{MIGRATIONS[no]};PRAGMA user_version = {no + 1};COMMIT;")
                except sqlite3.Error:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
        finally:
            conn.close()
        _ready_day = today


@contextmanager
def read() -> Iterator[sqlite3.Connection]:
    ensure_ready()
    conn = _open()
    try:
        conn.execute("BEGIN")  # 한 화면의 여러 조회가 같은 시점을 보게 한다
        yield conn
    finally:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        conn.close()


@contextmanager
def write() -> Iterator[sqlite3.Connection]:
    """BEGIN IMMEDIATE 라 쓰기는 한 번에 하나씩 — 확인하고 넣는 사이에 다른 PC 가 끼어들지 못한다."""
    ensure_ready()
    conn = _open()
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def rows(conn: sqlite3.Connection, sql: str, args: Any = ()) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute(sql, args)]


def one(conn: sqlite3.Connection, sql: str, args: Any = ()) -> dict[str, Any] | None:
    r = conn.execute(sql, args).fetchone()
    return dict(r) if r else None


def scalar(conn: sqlite3.Connection, sql: str, args: Any = ()) -> int:
    return int(conn.execute(sql, args).fetchone()[0] or 0)


def insert(conn: sqlite3.Connection, table: str, data: dict[str, Any]) -> int:
    cols = ", ".join(data)
    return int(conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({', '.join('?' * len(data))})", list(data.values())).lastrowid)


def update(conn: sqlite3.Connection, table: str, row_id: int, data: dict[str, Any]) -> None:
    conn.execute(f"UPDATE {table} SET {', '.join(f'{k} = ?' for k in data)} WHERE id = ?", [*data.values(), row_id])


def get_meta(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    r = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return r[0] if r else default


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))


def audit(conn: sqlite3.Connection, action: str, ref_type: str, ref_id: Any, detail: Any = "") -> None:
    text = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False)
    conn.execute("INSERT INTO audit_log (at, action, ref_type, ref_id, detail) VALUES (?, ?, ?, ?, ?)", (now(), action, ref_type, str(ref_id), text))


def next_no(conn: sqlite3.Connection, table: str, col: str, prefix: str, day: str) -> str:
    head = f"{prefix}-{day.replace('-', '')}-"
    used = [r[0] for r in conn.execute(f"SELECT {col} FROM {table} WHERE {col} LIKE ?", (head + "%",))]
    return f"{head}{max([int(n[len(head):]) for n in used] + [0]) + 1:02d}"
