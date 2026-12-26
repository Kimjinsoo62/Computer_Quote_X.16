# -*- coding: utf-8 -*-
"""GitHub 업데이트: 원격 확인 → 승인 후 갱신 → 재시작.

늘 공개 저장소의 main 에서 받는다. 이 PC 의 상태는 Git 오류 문구가 아니라 커밋 관계로 판단한다(_inspect).
- 이어지는 기록이고 겹치는 파일이 없음 → fast-forward (이 PC 에서 고친 다른 파일은 그대로 둠)
- 기록이 끊겼거나(저장소 기록이 새로 쓰임) 갈라졌거나 고친 파일이 겹침 → 승인을 따로 받고(force)
  백업 브랜치(update-backup/시각)에 담은 뒤 최신 버전으로 맞춘다. 백업에 실패하면 아무것도 바꾸지 않는다.
- 이 PC 가 GitHub 와 같거나 앞섬(아직 올리지 않은 커밋) → 최신 버전. 되돌리지 않는다.

update.bat 은 `python -m app.update_service`로 같은 코드를 쓴다. 표준 라이브러리만 import 한다(구성요소가 빠져도 동작).
"""
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# GitHub 저장소 이름이 바뀌면 예전 이름을 여기에 추가한다.
REPO_NAME = "Computer_Quote_X.16"
OLD_REPO_NAMES = ("Computer_Quote_9.0", "Computer_Quote_X.15")
# 공개 저장소라 로그인 없이 받을 수 있다. 다른 PC 의 origin 이 SSH 주소이거나
# 사용자 이름이 붙은 주소(https://아이디@github.com/...)면 Git 이 로그인 창을 띄우므로,
# 업데이트는 항상 이 익명 HTTPS 주소에서 받는다.
REPO_URL = f"https://github.com/Kimjinsoo62/{REPO_NAME}.git"
REMOTE = "origin"
BRANCH = "main"
UPSTREAM = f"{REMOTE}/{BRANCH}"
BACKUP_PREFIX = "update-backup/"
# 2026-10-05 이전 설치본은 이 업무 파일들을 Git 이 추적한다. 새 버전에는 없으므로 그대로 맞추면 지워진다.
# 추적만 풀어 파일은 남긴다(REPAIR_UPDATE.bat 의 목록과 같게).
KEEP_DATA_FILES = ("quote_info.json", "task_reports.json", "coupang_config.json")

# 로그인 창 · 터미널 암호 입력을 모두 막는 환경 변수(실패하면 바로 오류로 돌아온다).
_NO_PROMPT_ENV = {
    "GIT_TERMINAL_PROMPT": "0",
    "GCM_INTERACTIVE": "never",
    "GIT_ASKPASS": "echo",
    "SSH_ASKPASS": "echo",
    "LC_ALL": "C",  # 오류 문구를 영어로 고정해 _explain 이 알아보게 한다
}
# 전역 자격 증명 도우미(Git Credential Manager · gh)를 이 명령에서만 끈다.
_NO_CREDENTIAL = ("-c", "credential.helper=", "-c", "credential.interactive=false")


def _git(*args: str, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(
        # safe.directory: 폴더를 복사해 왔거나 다른 Windows 계정이 만든 경우 Git 이 거부하지 않게 이 폴더만 허용한다
        ["git", *_NO_CREDENTIAL, "-c", f"safe.directory={BASE_DIR.as_posix()}", *args],
        cwd=BASE_DIR,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=_NO_WINDOW,
        env={**os.environ, **_NO_PROMPT_ENV},
    )


# GitHub 에서 ZIP 으로 받은 설치본에는 .git 폴더가 없어 fetch/pull 을 할 수 없다.
# 어느 커밋에서 받은 ZIP 인지 알 수 없으므로 저장소로 바꾸지 않고 안내만 한다.
ZIP_INSTALL_MESSAGE = (
    "ZIP 파일로 받은 설치본이라 [업데이트]를 쓸 수 없습니다.\n\n"
    "GitHub 에서 새 ZIP 을 받아 압축을 풀고 install.bat → START.bat 으로 다시 설치하거나,\n"
    "git clone 으로 설치하면 다음부터 [업데이트] 버튼을 쓸 수 있습니다.\n"
    "(견적정보 · 거래처 · 작업내역서 · 보관함 파일은 새 폴더로 복사해 옮기세요)"
)


def _is_git_install() -> bool:
    return (BASE_DIR / ".git").exists()


def _migrate_remote(remote: str = REMOTE) -> None:
    """원격 주소를 로그인이 필요 없는 공개 HTTPS 주소(REPO_URL)로 맞춘다.

    예전 저장소 이름 · SSH 주소(git@github.com:...) · 아이디가 붙은 주소 모두 바꾼다
    (GitHub 리다이렉트나 자격 증명에 기대지 않도록). 다른 저장소를 가리키면 건드리지 않는다.
    """
    url = _git("remote", "get-url", remote).stdout.strip()
    if not url:
        _git("remote", "add", remote, REPO_URL)
        return
    names = (REPO_NAME, *OLD_REPO_NAMES)
    tail = url.lower().rstrip("/")
    if tail.endswith(".git"):
        tail = tail[:-4]
    if "github.com" in tail and any(tail.endswith("/" + n.lower()) for n in names):
        if url != REPO_URL:
            _git("remote", "set-url", remote, REPO_URL)


class UpdateError(Exception):
    """화면에 그대로 보여 줄 한글 안내."""


# (Git 오류에 들어 있는 글자, 안내). 위에서부터 처음 맞는 것을 쓴다.
_ERROR_HINTS = (
    (("dubious ownership",), "이 폴더를 다른 Windows 계정이 만들었거나 다른 PC 에서 복사해 와서 Git 이 막았습니다.\nGit for Windows 를 최신 버전으로 다시 설치한 뒤 해 보세요."),
    (("index.lock", "another git process"), "다른 Git 작업이 진행 중이거나 비정상 종료된 흔적(.git\\index.lock)이 있습니다.\n잠시 뒤 다시 해 보고, 계속되면 PC 를 다시 시작한 뒤 이 파일을 지우세요."),
    (("could not resolve host", "failed to connect", "could not connect", "connection timed out", "connection was reset", "connection was aborted", "recv failure", "network is unreachable"), "GitHub 에 연결할 수 없습니다. 인터넷 연결 · 방화벽을 확인하세요."),
    (("ssl certificate", "schannel", "certificate"), "보안 인증서 확인에 실패했습니다. PC 의 날짜 · 시간과 백신 · 회사 보안 프로그램을 확인하세요."),
    (("authentication", "could not read username", "terminal prompts disabled", "error: 403", "error: 401", "repository not found"), "저장소에 접근할 수 없습니다. 저장소가 비공개로 바뀌었거나 주소가 잘못되었습니다."),
    (("no space left", "disk full"), "디스크 공간이 부족합니다."),
    (("permission denied", "unable to unlink", "unable to create file", "access is denied", "invalid argument"), "프로그램 파일을 바꿀 수 없습니다. 열어 둔 파일(메모장 · Excel 등)을 닫고 다시 하세요."),
    (("bad object", "loose object", "object file", "corrupt", "not a git repository"), "이 PC 의 Git 정보(.git 폴더)가 손상되었습니다. 새로 설치한 뒤 data 폴더를 옮기세요."),
)


def _explain(text: str) -> str:
    text = text.strip()
    low = text.lower()
    hint = next((h for keys, h in _ERROR_HINTS if any(k in low for k in keys)), "Git 작업이 실패했습니다.")
    return f"{hint}\n\n[자세한 내용]\n{text[-600:]}" if text else hint


def _must(*args: str, timeout: int = 60) -> str:
    """실패하면 한글 안내가 든 UpdateError 를 낸다."""
    r = _git(*args, timeout=timeout)
    if r.returncode != 0:
        raise UpdateError(_explain(r.stderr or r.stdout))
    return r.stdout


def _names(*args: str) -> set[str]:
    """-z 로 받은 파일 이름 목록(한글 이름이 이스케이프되지 않게)."""
    return {n for n in _must(*args).split("\0") if n}


def _is_ancestor(a: str, b: str) -> bool:
    r = _git("merge-base", "--is-ancestor", a, b)
    if r.returncode not in (0, 1):
        raise UpdateError(_explain(r.stderr))
    return r.returncode == 0


def _colliding_untracked() -> list[str]:
    """새 버전이 덮어쓸, Git 이 추적하지 않는 파일(내용이 다른 것만)."""
    tree = {}
    for line in _must("ls-tree", "-r", "-z", UPSTREAM).split("\0"):
        if line:
            meta, name = line.split("\t", 1)
            tree[name] = meta.split()[2]
    tracked = _names("ls-files", "-z")
    out = []
    for name in sorted(set(tree) - tracked):
        if (BASE_DIR / name).is_file() and _must("hash-object", "--", name).strip() != tree[name]:
            out.append(name)
    return out


def _commit_keys(rng: str) -> list[tuple[str, str]]:
    """(작성 시각 + 제목, 표시할 줄). 기록이 새로 쓰이면 해시만 바뀌므로 이것으로 같은 커밋을 알아본다."""
    rows = []
    for line in _must("log", "--date=short", "--pretty=format:%at %s%x09%h %ad %s", rng).splitlines():
        key, _, text = line.partition("\t")
        if text:
            rows.append((key, text))
    return rows


def _inspect() -> dict:
    """fetch 한 뒤 이 PC 와 origin/main 의 관계를 정리한다."""
    head = _must("rev-parse", "HEAD").strip()
    target = _must("rev-parse", UPSTREAM).strip()
    info = {"head": head, "target": target, "behind": 0, "commits": [], "dirty": False,
            "needs_reset": False, "reason": "", "files": [], "local_commits": []}
    modified = _names("diff", "--name-only", "-z", "HEAD")
    info["dirty"] = bool(modified)
    if _is_ancestor(target, head):
        return info  # 같거나 앞섬
    fast_forward = _is_ancestor(head, target)
    new, old = _commit_keys(f"{head}..{target}"), _commit_keys(f"{target}..{head}")
    new_keys, old_keys = {k for k, _ in new}, {k for k, _ in old}
    commits = [t for k, t in new if k not in old_keys]
    info["local_commits"] = [t for k, t in old if k not in new_keys][:30]
    info["behind"], info["commits"] = len(commits), commits[:30]
    blocked = set(_colliding_untracked())
    if fast_forward:
        blocked |= modified & _names("diff", "--name-only", "-z", head, target)
        if blocked:
            info.update(needs_reset=True, reason="이 PC 에서 고친 파일이 새 버전과 겹칩니다.")
    else:
        blocked |= modified
        reason = ("이 PC 에만 있는 커밋이 있어 새 버전과 이어지지 않습니다." if info["local_commits"]
                  else "GitHub 저장소의 기록이 새로 정리되어 이 PC 의 기록과 이어지지 않습니다.")
        info.update(needs_reset=True, reason=reason)
    if info["needs_reset"]:
        info["files"] = sorted((blocked | modified) - set(KEEP_DATA_FILES))
    return info


def _fetch(timeout: int) -> None:
    """REPO_URL 에서 익명으로 받아 origin/main 을 갱신한다."""
    _migrate_remote()
    _must("fetch", REPO_URL, f"+refs/heads/{BRANCH}:refs/remotes/{UPSTREAM}", timeout=timeout)


def _backup() -> str:
    """지금 커밋과 고친 파일 · 덮어쓰일 파일을 백업 브랜치 하나에 담고 그 이름을 돌려준다."""
    extra = _colliding_untracked()
    _must("add", "-u", timeout=120)
    if extra:
        _must("add", "-f", "--", *extra)
    # stash create 는 커밋만 만들고 작업 폴더를 바꾸지 않는다. 사용자 이름이 없는 PC 에서도 되게 이름을 준다.
    commit = _must("-c", "user.name=update", "-c", "user.email=update@localhost",
                   "stash", "create", "update backup", timeout=120).strip()
    name = BACKUP_PREFIX + time.strftime("%Y%m%d-%H%M%S")
    _must("branch", name, commit or "HEAD")
    return name


def _reset_to_upstream() -> str:
    name = _backup()
    _must("rm", "-q", "--cached", "--ignore-unmatch", "--", *KEEP_DATA_FILES)
    try:
        _must("reset", "--hard", UPSTREAM, timeout=120)
    except UpdateError as e:
        raise UpdateError(f"{e}\n\n일부 파일만 바뀌었을 수 있습니다. 원인을 해결한 뒤 다시 업데이트하세요.\n고친 내용은 백업 브랜치 {name} 에 있습니다.") from e
    return name


def _guarded(fn) -> dict:
    if not _is_git_install():
        return {"ok": False, "message": ZIP_INSTALL_MESSAGE}
    try:
        return fn()
    except UpdateError as e:
        return {"ok": False, "message": str(e)}
    except FileNotFoundError:
        return {"ok": False, "message": "Git이 설치되어 있지 않습니다. https://git-scm.com 에서 설치한 뒤 프로그램을 다시 시작하세요."}
    except subprocess.TimeoutExpired:
        return {"ok": False, "message": "시간이 초과되었습니다. 네트워크를 확인하고 다시 하세요."}


def check_update() -> dict:
    """원격 저장소를 fetch 해 받을 커밋이 있는지, 그대로 받을 수 있는지 알려 준다."""
    def run() -> dict:
        _fetch(90)
        return {"ok": True, "upstream": UPSTREAM, **_inspect()}
    return _guarded(run)


def apply_update(force: bool = False, head: str = "", target: str = "") -> dict:
    """새 버전으로 갱신한다. 백업 뒤 맞추기(needs_reset)는 force 이고, 승인할 때 본 head · target 과 같을 때만 한다."""
    def run() -> dict:
        _fetch(180)
        info = _inspect()
        before, backup = info["head"], ""
        if info["needs_reset"]:
            if not force:
                return {"ok": False, "needs_reset": True,
                        "message": info["reason"] + "\n화면을 새로고침(F5)하고 [업데이트]를 다시 누르면 백업한 뒤 맞출 수 있습니다."}
            if (head, target) != (before, info["target"]):
                return {"ok": False, "message": "확인하는 사이에 내용이 바뀌었습니다. [업데이트]를 다시 눌러 주세요."}
            backup = _reset_to_upstream()
        elif before != info["target"] and not _is_ancestor(info["target"], before):
            _must("merge", "--ff-only", UPSTREAM, timeout=120)
        changed = _names("diff", "--name-only", "-z", before, "HEAD")
        return {"ok": True, "changed_files": len(changed), "deps_changed": "requirements.txt" in changed, "backup": backup}
    return _guarded(run)


def schedule_restart() -> dict:
    """update.bat restart 를 새 창에서 실행(의존성 확인 후 START.bat)하고 현재 서버를 끝낸다."""
    script = BASE_DIR / "update.bat"
    if not script.exists():
        return {"ok": False, "message": "update.bat 파일을 찾을 수 없습니다."}

    def run():
        time.sleep(1)
        subprocess.Popen(
            ["cmd.exe", "/c", "start", "cmd.exe", "/c", str(script), "restart"],
            cwd=BASE_DIR,
        )
        os._exit(0)

    threading.Thread(target=run, daemon=True).start()
    return {"ok": True, "message": "재시작을 시작했습니다."}


def _cli() -> int:
    """update.bat 용. 0 = 최신이거나 갱신함, 1 = 실패, 2 = 사용자가 취소."""
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")
    info = check_update()
    if not info["ok"]:
        print("[업데이트 실패]\n" + info["message"])
        return 1
    if not info["behind"] and not info["needs_reset"]:
        print("이미 최신 버전입니다.")
        return 0
    print(f"새 업데이트 {info['behind']}건")
    for line in info["commits"]:
        print("  " + line)
    if info["needs_reset"]:
        print("\n" + info["reason"])
        print("지금 상태를 백업한 뒤 프로그램 파일을 최신 버전으로 맞춥니다. data 폴더의 업무 데이터는 그대로 둡니다.")
        for title, rows in (("최신 버전으로 바뀔, 이 PC 에서 고친 파일", info["files"]), ("이 PC 에만 있는 커밋", info["local_commits"])):
            if rows:
                print(f"{title}:")
                for row in rows:
                    print("  " + row)
        try:
            answer = input("진행할까요? (Y/N): ")
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            print("업데이트를 취소했습니다.")
            return 2
    result = apply_update(info["needs_reset"], info["head"], info["target"])
    if not result["ok"]:
        print("[업데이트 실패]\n" + result["message"])
        return 1
    print(f"업데이트했습니다. (변경 파일 {result['changed_files']}개)")
    if result["backup"]:
        print("백업 브랜치: " + result["backup"])
    return 0


if __name__ == "__main__":
    sys.exit(_cli())
