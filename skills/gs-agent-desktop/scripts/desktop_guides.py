"""Read installed Praxis GS desktop guidance. Requires neither a live desktop nor a DLL."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import stat


@dataclass(frozen=True)
class _Guide:
    name: str
    aliases: tuple[str, ...]
    summary: str
    main: str
    refs: tuple[str, ...]


_GUIDES = (
    _Guide("agent-desktop", ("desktop", "agent-desktop", "gs-agent-desktop"),
           "GS 操作流程、授权、观察、回执与安全恢复", "SKILL.md",
           ("references/read-only.md", "references/task-flow.md")),
    _Guide("agent-desktop-windows", ("windows", "agent-desktop-windows", "platform"),
           "Windows x64 会话、窗口身份与故障排查", "references/windows.md",
           ("references/runtime.md", "references/window-inventory.md", "references/application-lifecycle.md")),
    _Guide("agent-desktop-ffi", ("ffi", "agent-desktop-ffi"),
           "随包 Windows x64 DLL 的来源、ABI、构建与核验", "references/window-build.md", ()),
)
_ROOT = Path(__file__).resolve().parents[1]


class GuideError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _read(relative):
    # Only catalogue entries reach this function. Reject links and mount points
    # inside the installed package before traversing them.
    try:
        path = _ROOT
        for part in relative.split("/"):
            path = path / part
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                raise GuideError("guide_unavailable")
        if not stat.S_ISREG(info.st_mode) or info.st_size > 1_048_576:
            raise GuideError("guide_unavailable")
        data = path.read_bytes()
        text = data.decode("utf-8-sig")
        if len(data) != info.st_size or not text.strip() or "\x00" in text:
            raise GuideError("guide_unavailable")
        return text
    except (OSError, UnicodeError):
        raise GuideError("guide_unavailable") from None


def skills(command="list", name=None, *, full=False, reference=None):
    """Return a detached JSON-compatible result. Alias lookup never accepts an arbitrary path."""
    if type(command) is not str or type(full) is not bool:
        raise GuideError("invalid_input")
    if command in ("path", "list"):
        if name is not None or full or reference is not None:
            raise GuideError("invalid_input")
        if command == "path":
            return dict(location="skill", available=[g.name for g in _GUIDES],
                        note="GS 随包指南。仅从当前 Skill 安装目录读取，使用原版别名查找。")
        result = []
        for guide in _GUIDES:
            item = dict(name=guide.name, aliases=list(guide.aliases),
                        summary=guide.summary, references=list(guide.refs))
            if guide.name == "agent-desktop-windows":
                item.update(platform="windows", current=True)
            result.append(item)
        return {"skills": result}
    if command != "get" or type(name) is not str or not name.isascii():
        raise GuideError("invalid_input")
    guide = next((g for g in _GUIDES if name.strip().lower() in g.aliases), None)
    if guide is None:
        raise GuideError("invalid_input")
    if reference is not None:
        if full or type(reference) is not str or not reference.isascii():
            raise GuideError("invalid_input")
        for ref in guide.refs:
            if reference.lower() in (ref, Path(ref).name, Path(ref).stem):
                return dict(skill=guide.name, reference=ref, content=_read(ref))
        raise GuideError("invalid_input")
    body = _read(guide.main)
    if full:
        for ref in guide.refs:
            body = body.rstrip("\r\n") + "\n\n--- " + ref + " ---\n\n" + _read(ref)
    return dict(skill=guide.name, full=full, content=body)
