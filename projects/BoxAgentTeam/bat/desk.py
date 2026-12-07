"""研发工作台：2.2 及之后节点与外界交互的**唯一**接口。

总纲 2.0 通讯纪律的物理落地：

- 研发看不到用户、看不到网页 —— 本模块不提供任何消息读取接口；
- 研发绝对不回复用户消息 —— 本模块不提供任何消息写入接口；
- 研发只能读工单、改工单状态、往产品包里写文件、把包交给客户。

产物分两类，**不能混**：

    data/packages/<工单号>/   产品包目录：只放客户要用的软件（html/css/js）
    data/internal/            内部文稿：需求说明书、设计笔记，永不外发

客户在聊天里拿到的是产品包压缩包；需求说明书这类东西只留在 internal，
既不出现在交付物列表里，也不该被拼进播报消息。

换句话说：想在这里加一句 store.append，就是打破隔离边界，
必须先改总纲的规矩，而不是在代码里顺手加一行。
"""

from __future__ import annotations

import json
import os
import re
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from bat import config, observe, store


def open_tickets(limit: int = 1) -> List[Dict[str, Any]]:
    """待开工的工单（accepted），按登记先后。"""
    return store.tickets(status="accepted")[:limit]


def get_ticket(ticket_id: str) -> Optional[Dict[str, Any]]:
    for row in store.tickets():
        if str(row.get("id")) == ticket_id:
            return row
    return None


def claim(ticket_id: str) -> bool:
    """原子认领，抢不到说明别人已经在做。"""
    return store.claim_ticket(ticket_id)


def release(ticket_id: str) -> None:
    """失败退回 accepted，等下一轮重试。"""
    store.update_ticket(ticket_id, status="accepted")


def block(ticket_id: str, reason: str) -> Optional[Dict[str, Any]]:
    """信息不足或做不了：交给客服去问客户，研发自己不去找客户。"""
    return store.update_ticket(ticket_id, status="blocked", comment=reason)


# ── 产品包：目录里只放客户要用的软件 ──────────────────────────────
def package_dir(ticket_id: str) -> Path:
    """工单对应的产品包目录（工单号只留安全字符，避免路径穿越）。"""
    safe = re.sub(r"[^0-9A-Za-z_-]", "", str(ticket_id)) or "package"
    return config.PACKAGES_DIR / safe


def package_files(ticket_id: str) -> List[str]:
    """产品包里已有的文件（相对路径，正斜杠）。"""
    root = package_dir(ticket_id)
    if not root.is_dir():
        return []
    return sorted(
        p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()
    )


def _inside(root: Path, target: Path) -> bool:
    """target 是否在 root 里（含 root 本身）。

    用 abspath + normcase 而不是 resolve()：Windows 上 resolve(realpath) 对
    「还不存在的目录」与「刚建好的目录」可能返回不同大小写的路径，拿它做包含判定
    会偶发误判（实测研发写 style.css 时被拒过两次）。这里只看字符串层级的路径。
    """
    a = os.path.normcase(os.path.abspath(str(root)))
    b = os.path.normcase(os.path.abspath(str(target)))
    return b == a or b.startswith(a + os.sep)


def write_file(ticket_id: str, path: str, content: str) -> str:
    """往产品包里写一个文件，返回相对路径；不合法就返回以「写不了」开头的说明。

    只允许包内相对路径：产品包最终会整目录打成 zip 交给客户，
    一个 ../ 就能把服务器上的文件带出去。
    """
    rel = Path(str(path or "").replace("\\", "/"))
    if not rel.parts or rel.is_absolute() or any(p in ("", "..") for p in rel.parts):
        return "写不了：路径必须是产品包内的相对路径，例如 index.html / app.js"
    root = package_dir(ticket_id)
    target = root / rel
    if not _inside(root, target):
        return "写不了：路径跑到产品包外面了"
    existing = package_files(ticket_id)
    if rel.as_posix() not in existing and len(existing) >= config.DEV_MAX_FILES:
        return f"写不了：一个产品包最多 {config.DEV_MAX_FILES} 个文件，先合并或删减"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(str(content)[: config.DEV_MAX_FILE_CHARS], encoding="utf-8")
    return rel.as_posix()


def write_note(ticket_id: str, name: str, content: str) -> str:
    """写内部文稿（需求说明书、设计笔记）：落 internal，不交付、不展示。"""
    config.ensure_dirs()
    safe = Path(str(name).replace("\\", "/")).name or "note.md"
    path = config.INTERNAL_DIR / f"{package_dir(ticket_id).name}-{safe}"
    text = re.sub(r"\n{3,}", "\n\n", str(content))[: config.DEV_MAX_DELIVERABLE_CHARS]
    path.write_text(text, encoding="utf-8")
    return path.name


def write_build(ticket_id: str, record: Dict[str, Any]) -> str:
    """追一条构建凭据（data/internal/<工单号>-build.json）。

    这是「产物到底是谁写的」的唯一可核查证据：模型名、起止时间、每次工具调用
    写了哪个文件多少字、重试几次、交付后状态。只进 internal，不进产品包。
    一单多次构建（返工）就按顺序追加，旧记录不覆盖。
    """
    config.ensure_dirs()
    path = config.INTERNAL_DIR / f"{package_dir(ticket_id).name}-build.json"
    history: List[Dict[str, Any]] = []
    if path.is_file():
        try:
            history = json.loads(path.read_text(encoding="utf-8")).get("builds") or []
        except (json.JSONDecodeError, OSError):  # 记录坏了不能拖垮交付
            history = []
    history.append(record)
    payload = {"ticket": package_dir(ticket_id).name, "builds": history}
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path.name


def deliver(ticket_id: str, note: str = "") -> Optional[Dict[str, Any]]:
    """把产品包目录打成 zip 交给客户，并记下给客服看的内部备注。

    包里一个文件都没有就别交：宁可释放回 accepted 重做，
    也不能交给客户一个空包。
    """
    files = package_files(ticket_id)
    if not files:
        observe.count("dev.deliver_empty")
        return None
    if get_ticket(ticket_id) is None:
        # 模型有时会把工单号写错：包里就算有文件，也不能凭空造一张单的交付
        observe.count("dev.deliver_orphan")
        observe.event("dev.deliver_orphan", ticket=ticket_id, files=len(files))
        return None

    config.ensure_dirs()
    root = package_dir(ticket_id)
    zip_path = config.DELIVERABLES_DIR / f"{root.name}-产品包.zip"
    if zip_path.exists():
        # 返工不覆盖旧包：客户手里那份已经下载走了，新版另起一个版本号
        n = 2
        while (config.DELIVERABLES_DIR / f"{root.name}-产品包-v{n}.zip").exists():
            n += 1
        zip_path = config.DELIVERABLES_DIR / f"{root.name}-产品包-v{n}.zip"

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel in files:
            zf.write(root / rel, arcname=rel)

    return store.update_ticket(
        ticket_id,
        status="delivered",
        delivery=zip_path.name,
        package=root.name,
        comment=note,
    )
