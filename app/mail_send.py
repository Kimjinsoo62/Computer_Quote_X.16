# -*- coding: utf-8 -*-
"""견적서 메일 발송: 앱 안 발송 창 → Gmail(SMTP)로 견적서 Excel · PDF 를 첨부해 보낸다.

흐름
1. 카드 서식 미리보기의 [✉️ 이메일] → /api/download/excel?…&email=1 이 Excel 을 만들어 초안(draft)으로 잠시 보관하고
   받는 사람(견적처 이메일) · 참조(공급자 이메일) · 제목 · 본문을 채워 돌려준다.
   이미 만든 견적서(견적서 목록의 보관 파일 · 찜/바구니 견적서)는 /api/mail/draft 가 그 파일로 초안을 만든다.
2. 화면의 발송 창에서 고친 뒤 [보내기] → /api/mail/send 가 초안의 Excel 과(또는) PDF 를 첨부해 Gmail 로 보낸다.
   PDF 는 보낼 때 app/pdf_export.py 로 만든다(서식 미리보기에서 이미 만든 PDF 가 있으면 그대로 쓴다).

보내는 계정(Gmail 주소 + 앱 비밀번호)은 app_settings.json 의 mail_smtp 에 둔다(저장소에 올라가지 않음).
비밀번호는 Windows DPAPI 로 암호화해 이 PC · 이 Windows 사용자만 풀 수 있다.
"""
from __future__ import annotations

import base64
import ctypes
import html
import io
import re
import smtplib
import ssl
import threading
import time
import uuid
import zipfile
from ctypes import wintypes
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Any

from app import pdf_export
from app.phone_format import format_phone
from app.app_settings import get_setting, set_setting

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 465
SMTP_TIMEOUT_SEC = 30
MAIL_KEY = "mail_smtp"
PART_LINK_TOOLTIP = "컴퓨존 상품 페이지 열기"  # excel_export._part_link 의 tooltip 앞부분과 같아야 한다
DRAFT_TTL_SEC = 60 * 60  # 발송 창을 열어 두고 1시간 안에 보내지 않으면 첨부 초안을 버린다

_EMAIL_RE = re.compile(r"^[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+$")
_drafts_lock = threading.Lock()
_drafts: dict[str, dict[str, Any]] = {}


# ---------------------------------------------------------------------------
# 앱 비밀번호 암호화 (Windows DPAPI)
# ---------------------------------------------------------------------------
class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data: bytes) -> _Blob:
    buf = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))


def _dpapi(data: bytes, encrypt: bool) -> bytes:
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    src, out = _blob(data), _Blob()
    fn = crypt32.CryptProtectData if encrypt else crypt32.CryptUnprotectData
    if not fn(ctypes.byref(src), None, None, None, None, 0, ctypes.byref(out)):
        raise OSError("비밀번호 암호화/복호화에 실패했습니다(다른 Windows 사용자로 저장했을 수 있습니다).")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(out.pbData)


# ---------------------------------------------------------------------------
# 보내는 계정
# ---------------------------------------------------------------------------
def get_account() -> dict[str, Any]:
    """화면용: 비밀번호는 돌려주지 않는다."""
    cfg = get_setting(MAIL_KEY, {}) or {}
    user = str(cfg.get("user") or "")
    return {"user": user, "configured": bool(user and cfg.get("password"))}


def _password() -> str:
    cfg = get_setting(MAIL_KEY, {}) or {}
    enc = cfg.get("password") or ""
    if not enc:
        return ""
    return _dpapi(base64.b64decode(enc), encrypt=False).decode("utf-8")


def _login(user: str, password: str) -> smtplib.SMTP_SSL:
    smtp = smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=SMTP_TIMEOUT_SEC, context=ssl.create_default_context())
    try:
        smtp.login(user, password)
    except (smtplib.SMTPAuthenticationError, smtplib.SMTPServerDisconnected) as e:
        # 잘못된 계정이면 Gmail 이 535 대신 연결을 끊어 버리기도 한다
        smtp.close()
        raise ValueError(
            "Gmail 로그인에 실패했습니다. 일반 비밀번호가 아니라 Google 계정의 '앱 비밀번호'(16자리)를 넣어 주세요."
        ) from e
    return smtp


def set_account(user: str, password: str) -> dict[str, Any]:
    """Gmail 에 실제로 로그인해 확인한 뒤 저장한다. 비밀번호가 비어 있으면 주소만 바꾼다(기존 비밀번호 유지)."""
    user = (user or "").strip()
    password = re.sub(r"\s+", "", password or "")  # 앱 비밀번호는 4자리씩 띄어 보여 준다
    if not _EMAIL_RE.match(user):
        raise ValueError("보내는 Gmail 주소를 확인해 주세요.")
    if not password:
        password = _password()
        if not password:
            raise ValueError("앱 비밀번호를 입력해 주세요.")
    _login(user, password).quit()
    set_setting(MAIL_KEY, {"user": user, "password": base64.b64encode(_dpapi(password.encode("utf-8"), True)).decode()})
    return get_account()


# ---------------------------------------------------------------------------
# 초안 (첨부 Excel 을 발송할 때까지 잠시 보관)
# ---------------------------------------------------------------------------
def compose_fields(info: dict[str, Any], model: str, total: int, quote_date: str,
                   label: str = "견적서") -> dict[str, str]:
    """받는 사람 = 견적처 이메일, 참조 = 공급자(나) 이메일. 제목 · 본문은 견적정보로 채운다(모르는 금액 · 견적일 줄은 뺀다)."""
    from app.excel_export import distinct_manager  # 담당자가 상호와 같으면 한 번만 쓴다

    customer = (info.get("customer_name") or "").strip()
    manager = distinct_manager(info.get("customer_manager"), customer)
    supplier = (info.get("supplier_name") or "").strip()
    to_addr = (info.get("customer_email") or "").strip()
    cc_addr = (info.get("supplier_email") or "").strip()
    if cc_addr.lower() == to_addr.lower():
        cc_addr = ""
    # 서류 종류별 본문 줄 이름 (제목, 금액, 날짜)
    title_name, total_name, date_name = {
        "거래명세서": ("내용", "합계 금액", "발행일"),
        "작업내역서": ("작업", "합계 금액", "접수일"),
    }.get(label, ("모델", "견적 금액", "견적일"))
    greet = " ".join(x for x in (customer, manager) if x) or "고객"
    signature = "\n".join(
        x
        for x in (
            " ".join(y for y in (supplier, distinct_manager(info.get("supplier_manager"), supplier)) if y),
            " / ".join(y for y in (format_phone(info.get("supplier_phone")), (info.get("supplier_email") or "").strip()) if y),
        )
        if x
    )
    body = (
        f"{greet}님 안녕하세요.\n\n"
        f"요청하신 {label}를 첨부해 드립니다.\n\n"
        + (f"- {title_name}: {model}\n" if model else "")
        + (f"- {total_name}: {total:,}원 (VAT 포함)\n" if total else "")
        + (f"- {date_name}: {quote_date}\n" if quote_date else "")
        + "\n"
        "검토하신 뒤 궁금한 점이 있으시면 편하게 연락 주세요.\n감사합니다.\n"
    )
    if signature:
        body += f"\n{signature}\n"
    return {
        "to": to_addr,
        "cc": cc_addr,
        "subject": f"[{label}] " + (f"{model} 견적 안내" if label == "견적서" else f"{model or customer} 안내") + (f" - {supplier}" if supplier else ""),
        "body": body,
    }


def add_draft(xlsx_bytes: bytes, filename: str, pdf_key: str = "", pdf_bytes: bytes = b"", csv_bytes: bytes = b"") -> str:
    """pdf_bytes 를 주면(📤 PDF 로 올린 견적서의 원본) 변환하지 않고 그 PDF 를 첨부한다."""
    now = time.time()
    draft_id = uuid.uuid4().hex
    with _drafts_lock:
        for key in [k for k, d in _drafts.items() if now - d["at"] > DRAFT_TTL_SEC]:
            _drafts.pop(key, None)
        _drafts[draft_id] = {"at": now, "data": xlsx_bytes, "filename": filename, "pdf_key": pdf_key, "pdf": pdf_bytes, "csv": csv_bytes}
    return draft_id


def strip_part_links(xlsx: bytes) -> bytes:
    """보관본에만 넣는 컴퓨존 부품 링크(excel_export part_links, 구매용)를 뺀다. 고객에게 가는 파일이라 링크만 지우고 나머지는 그대로 둔다."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(xlsx)) as src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        files = {i.filename: src.read(i) for i in src.infolist()}
        for name in [n for n in files if re.fullmatch(r"xl/worksheets/[^/]+\.xml", n)]:
            xml = files[name].decode("utf-8")
            gone: list[str] = []

            def _drop(hit: re.Match) -> str:
                tag = hit.group(0)
                if PART_LINK_TOOLTIP not in html.unescape(tag):
                    return tag
                gone.extend(re.findall(r'\br:id="([^"]+)"', tag))
                return ""

            new = re.sub(r"<hyperlink\b[^>]*?(?:/>|>\s*</hyperlink>)", _drop, xml)
            if new == xml:
                continue
            files[name] = re.sub(r"<hyperlinks\b[^>]*>\s*</hyperlinks>", "", new).encode("utf-8")
            rels = f"xl/worksheets/_rels/{name.rsplit('/', 1)[1]}.rels"
            if rels in files:
                files[rels] = re.sub(
                    r"<Relationship\b[^>]*?/>",
                    lambda r: "" if any(f'Id="{i}"' in r.group(0) for i in gone) else r.group(0),
                    files[rels].decode("utf-8"),
                ).encode("utf-8")
        for info in src.infolist():
            dst.writestr(info, files[info.filename])
    return out.getvalue()


def _split_addrs(text: str) -> list[str]:
    addrs = [a.strip() for a in re.split(r"[,;\s]+", text or "") if a.strip()]
    bad = [a for a in addrs if not _EMAIL_RE.match(a)]
    if bad:
        raise ValueError(f"이메일 주소를 확인해 주세요: {', '.join(bad)}")
    return addrs


def send_draft(draft_id: str, to: str, cc: str, subject: str, body: str, attach: list[str]) -> dict[str, Any]:
    """attach: 첨부 형식 목록 ("pdf", "xlsx", "csv"). 하나 이상 골라야 한다."""
    with _drafts_lock:
        draft = _drafts.get(draft_id)
    if not draft:
        raise LookupError("첨부할 서류가 만료되었습니다. [이메일]을 다시 눌러 주세요.")
    account = get_account()
    if not account["configured"]:
        raise PermissionError("보내는 Gmail 계정이 설정되어 있지 않습니다.")
    to_list, cc_list = _split_addrs(to), _split_addrs(cc)
    if not to_list:
        raise ValueError("받는 사람 이메일을 입력해 주세요.")
    kinds = [k for k in ("pdf", "xlsx", "csv") if k in (attach or [])]
    if not kinds:
        raise ValueError("첨부 형식(PDF · Excel · CSV)을 하나 이상 골라 주세요.")
    pdf_bytes = b""
    if "pdf" in kinds:
        # 계정 확인 뒤에 만든다: Excel 변환은 몇 초 걸린다. 변환 실패는 RuntimeError 로 그대로 올린다.
        pdf_bytes = draft["pdf"] or pdf_export.cached_pdf(draft["pdf_key"] or draft_id, lambda: draft["data"])

    msg = EmailMessage()
    msg["From"] = account["user"]
    msg["To"] = ", ".join(to_list)
    if cc_list:
        msg["Cc"] = ", ".join(cc_list)
    msg["Subject"] = (subject or "").strip() or draft["filename"].rsplit(".", 1)[0]
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid()
    msg.set_content(body or "")
    if "xlsx" in kinds:
        msg.add_attachment(
            draft["data"],
            maintype="application",
            subtype="vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            filename=draft["filename"],
        )
    if pdf_bytes:
        msg.add_attachment(
            pdf_bytes,
            maintype="application",
            subtype="pdf",
            filename=draft["filename"].rsplit(".", 1)[0] + ".pdf",
        )
    if "csv" in kinds:
        # 글자 그대로(BOM 포함) 보내려고 text 가 아닌 바이트로 붙인다
        msg.add_attachment(draft["csv"], maintype="text", subtype="csv", filename=draft["filename"].rsplit(".", 1)[0] + ".csv")
    smtp = _login(account["user"], _password())
    try:
        smtp.send_message(msg)
    finally:
        smtp.quit()
    with _drafts_lock:
        _drafts.pop(draft_id, None)
    return {"ok": True, "from": account["user"], "to": to_list, "cc": cc_list, "attach": kinds}
